#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tiktok.py — CLI pour relier un compte TikTok à Claude (skill « tiktok-manager »).

Fonctions :
  • Connexion OAuth 2.0 (Login Kit v2, PKCE desktop) avec rafraîchissement automatique du jeton
  • Profil + statistiques du compte (abonnés, likes, nombre de vidéos)
  • Liste des vidéos + statistiques par vidéo (vues, likes, commentaires, partages)
  • Analyse : taux d'engagement, top vidéos, meilleurs jours/heures, historique et croissance
  • Publication directe ou en brouillon (vidéo locale en chunks, vidéo par URL, carrousel photo)
  • File d'attente de publications planifiées (à exécuter via cron / tâche planifiée)
  • Réglages par défaut de publication (confidentialité, commentaires, hashtags…)

Aucune dépendance externe : Python 3.8+ et la bibliothèque standard suffisent.
Toutes les commandes acceptent --json pour une sortie lisible par une machine.

Données locales : ~/.tiktok-manager/ (ou $TIKTOK_MANAGER_HOME)
  config.json   identifiants de l'app + réglages par défaut
  tokens.json   jetons OAuth (permissions 600)
  history.jsonl instantanés de statistiques
  queue.json    publications planifiées
"""

import argparse
import base64
import csv
import datetime as dt
import hashlib
import http.server
import json
import math
import os
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from collections import Counter, defaultdict

VERSION = "1.1.0"

API_BASE = os.environ.get("TIKTOK_API_BASE", "https://open.tiktokapis.com").rstrip("/")
AUTH_URL = os.environ.get("TIKTOK_AUTH_URL", "https://www.tiktok.com/v2/auth/authorize/")

HOME = os.path.expanduser(os.environ.get("TIKTOK_MANAGER_HOME", "~/.tiktok-manager"))
CONFIG_PATH = os.path.join(HOME, "config.json")
TOKENS_PATH = os.path.join(HOME, "tokens.json")
PENDING_PATH = os.path.join(HOME, "pending_auth.json")
HISTORY_PATH = os.path.join(HOME, "history.jsonl")
QUEUE_PATH = os.path.join(HOME, "queue.json")

DEFAULT_REDIRECT = "http://127.0.0.1:8765/callback/"
DEFAULT_SCOPES = [
    "user.info.basic",
    "user.info.profile",
    "user.info.stats",
    "video.list",
    "video.upload",
    "video.publish",
]

USER_FIELDS = [
    "open_id", "union_id", "avatar_url", "display_name", "username",
    "bio_description", "profile_deep_link", "is_verified",
    "follower_count", "following_count", "likes_count", "video_count",
]
VIDEO_FIELDS = [
    "id", "title", "video_description", "create_time", "duration",
    "cover_image_url", "share_url", "embed_link",
    "view_count", "like_count", "comment_count", "share_count",
]
PRIVACY_LEVELS = ["PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "SELF_ONLY"]
PRIVACY_ALIASES = {
    "public": "PUBLIC_TO_EVERYONE", "tous": "PUBLIC_TO_EVERYONE", "everyone": "PUBLIC_TO_EVERYONE",
    "amis": "MUTUAL_FOLLOW_FRIENDS", "friends": "MUTUAL_FOLLOW_FRIENDS",
    "abonnes": "FOLLOWER_OF_CREATOR", "abonnés": "FOLLOWER_OF_CREATOR", "followers": "FOLLOWER_OF_CREATOR",
    "prive": "SELF_ONLY", "privé": "SELF_ONLY", "private": "SELF_ONLY", "moi": "SELF_ONLY",
}

MB = 1024 * 1024
MIN_CHUNK = 5 * MB
MAX_CHUNK = 64 * MB
DEFAULT_CHUNK = 10 * MB
MAX_VIDEO_BYTES = 4 * 1024 * MB

JOURS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]

JSON_MODE = False
RAISE_ON_DIE = False   # dans `queue run`, une erreur fatale ne doit pas interrompre toute la file


# ─────────────────────────────── utilitaires ────────────────────────────────

class TikTokError(Exception):
    def __init__(self, message, code=None, http_status=None, log_id=None):
        super().__init__(message)
        self.code = code
        self.http_status = http_status
        self.log_id = log_id


ERROR_HINTS = {
    "access_token_invalid": "Jeton invalide ou expiré : lancez `auth refresh` ou `auth login`.",
    "scope_not_authorized": "Le compte n'a pas accordé ce scope. Relancez `auth login` et cochez toutes les permissions.",
    "scope_permission_missed": "Le scope n'est pas activé sur votre app TikTok Developers (onglet Scopes).",
    "rate_limit_exceeded": "Trop de requêtes (6/min par jeton pour la publication). Patientez une minute.",
    "spam_risk_too_many_posts": "Limite quotidienne de publications atteinte pour ce compte.",
    "spam_risk_user_banned_from_posting": "Ce compte est temporairement interdit de publication par TikTok.",
    "reached_active_user_cap": "Quota quotidien d'utilisateurs actifs de votre app atteint.",
    "unaudited_client_can_only_post_to_private_accounts":
        "App non auditée : le compte TikTok doit être PRIVÉ pour publier, et les posts seront en SELF_ONLY. "
        "Passez l'audit TikTok pour lever la restriction.",
    "invalid_client": "Client key ou client secret refusé : recopiez-les depuis le portail (bonne version : Sandbox ou Production) puis relancez `setup`.",
    "invalid_grant": "Code d'autorisation expiré ou déjà utilisé : relancez `auth login`.",
    "invalid_request": "Requête refusée : vérifiez que la redirect_uri est identique à celle du portail.",
    "privacy_level_option_mismatch": "Le niveau de confidentialité n'est pas autorisé : vérifiez `creator-info`.",
    "url_ownership_unverified": "PULL_FROM_URL exige un domaine vérifié dans le portail développeur.",
    "file_format_check_failed": "Format refusé : utilisez MP4/MOV/WebM (H.264 conseillé).",
    "duration_check_failed": "Durée de vidéo hors limites pour ce compte (voir `creator-info`).",
    "frame_rate_check_failed": "Fréquence d'images non supportée (23 à 60 fps).",
    "picture_size_check_failed": "Résolution non supportée (360 px minimum, 4096 px maximum).",
}


def out(data, text=None):
    """Affiche du JSON en mode --json, sinon le texte humain."""
    if JSON_MODE:
        print(json.dumps(data, ensure_ascii=False, indent=2, default=str))
    else:
        print(text if text is not None else json.dumps(data, ensure_ascii=False, indent=2, default=str))


def info(msg):
    if not JSON_MODE:
        print(msg, file=sys.stderr)


def die(msg, code=1, extra=None):
    if RAISE_ON_DIE:
        raise TikTokError(msg, code=(extra or {}).get("code"))
    if JSON_MODE:
        payload = {"ok": False, "error": msg}
        if extra:
            payload.update(extra)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"✖ {msg}", file=sys.stderr)
    sys.exit(code)


def ensure_home():
    os.makedirs(HOME, exist_ok=True)
    try:
        os.chmod(HOME, stat.S_IRWXU)
    except OSError:
        pass


def read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except json.JSONDecodeError:
        die(f"Fichier JSON corrompu : {path}")


def write_json(path, data, private=False):
    ensure_home()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    if private:
        try:
            os.chmod(tmp, stat.S_IRUSR | stat.S_IWUSR)
        except OSError:
            pass
    os.replace(tmp, path)


def fmt_num(n):
    if n is None:
        return "—"
    n = float(n)
    for unit, div in (("Md", 1e9), ("M", 1e6), ("k", 1e3)):
        if abs(n) >= div:
            return f"{n / div:.1f}{unit}".replace(".0", "")
    return str(int(n))


def fmt_date(ts):
    if not ts:
        return "—"
    return dt.datetime.fromtimestamp(int(ts)).strftime("%d/%m/%Y %H:%M")


def now_ts():
    return int(time.time())


def parse_when(value):
    """Accepte '2026-12-24 18:00', '2026-12-24T18:00', '+2h', '+30m', '+1d' → timestamp."""
    v = value.strip()
    if v.startswith("+"):
        unit = v[-1].lower()
        amount = float(v[1:-1])
        mult = {"m": 60, "h": 3600, "d": 86400, "j": 86400}.get(unit)
        if not mult:
            raise ValueError("unité inconnue (m, h, d)")
        return int(time.time() + amount * mult)
    for f in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y %H:%M"):
        try:
            return int(dt.datetime.strptime(v, f).timestamp())
        except ValueError:
            continue
    raise ValueError(f"date illisible : {value!r} (ex. '2026-12-24 18:00' ou '+2h')")


def normalize_privacy(value):
    if not value:
        return None
    v = value.strip()
    up = v.upper()
    if up in PRIVACY_LEVELS:
        return up
    alias = PRIVACY_ALIASES.get(v.lower())
    if alias:
        return alias
    die(f"Confidentialité inconnue : {value}. Valeurs : {', '.join(PRIVACY_LEVELS)} ou public/amis/abonnes/prive")


# ───────────────────────────── configuration ────────────────────────────────

DEFAULT_CONFIG = {
    "client_key": "",
    "client_secret": "",
    "redirect_uri": DEFAULT_REDIRECT,
    "scopes": DEFAULT_SCOPES,
    "defaults": {
        "privacy_level": None,          # None = demander / utiliser l'option la plus restrictive dispo
        "disable_comment": False,
        "disable_duet": False,
        "disable_stitch": False,
        "is_aigc": False,
        "brand_content_toggle": False,
        "brand_organic_toggle": False,
        "hashtags": [],                 # ajoutés à la fin de chaque titre
        "chunk_size_mb": 10,
    },
}


def load_config():
    cfg = read_json(CONFIG_PATH, None) or json.loads(json.dumps(DEFAULT_CONFIG))
    # fusion des nouvelles clés par défaut
    for k, v in DEFAULT_CONFIG.items():
        if k not in cfg:
            cfg[k] = v
    for k, v in DEFAULT_CONFIG["defaults"].items():
        cfg["defaults"].setdefault(k, v)
    if os.environ.get("TIKTOK_CLIENT_KEY"):
        cfg["client_key"] = os.environ["TIKTOK_CLIENT_KEY"]
    if os.environ.get("TIKTOK_CLIENT_SECRET"):
        cfg["client_secret"] = os.environ["TIKTOK_CLIENT_SECRET"]
    cfg["client_key"] = "".join((cfg.get("client_key") or "").split())
    cfg["client_secret"] = "".join((cfg.get("client_secret") or "").split())
    return cfg


def require_app(cfg):
    if not cfg.get("client_key") or not cfg.get("client_secret"):
        die("App TikTok non configurée. Lancez : tiktok.py setup --client-key XXX --client-secret YYY "
            "(voir references/setup.md).")


# ──────────────────────────────── HTTP ──────────────────────────────────────

def http_request(method, url, headers=None, data=None, timeout=60, retries=3):
    headers = dict(headers or {})
    headers.setdefault("User-Agent", f"tiktok-manager-skill/{VERSION}")
    attempt = 0
    while True:
        attempt += 1
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read()
                return resp.status, dict(resp.headers), body
        except urllib.error.HTTPError as e:
            body = e.read()
            if e.code in (429, 500, 502, 503, 504) and attempt <= retries:
                wait = min(60, 2 ** attempt * (10 if e.code == 429 else 1))
                info(f"… HTTP {e.code}, nouvel essai dans {wait}s")
                time.sleep(wait)
                continue
            return e.code, dict(e.headers or {}), body
        except (urllib.error.URLError, socket.timeout, ConnectionError) as e:
            if attempt <= retries:
                time.sleep(2 ** attempt)
                continue
            raise TikTokError(f"Réseau injoignable ({url}) : {e}. Si vous êtes dans un bac à sable, "
                              f"autorisez open.tiktokapis.com dans les réglages réseau.")


def parse_api(status, body):
    try:
        payload = json.loads(body.decode("utf-8") or "{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise TikTokError(f"Réponse illisible (HTTP {status}) : {body[:200]!r}", http_status=status)
    err = payload.get("error") or {}
    if isinstance(err, str):   # format OAuth : {"error": "invalid_client", "error_description": "..."}
        err = {"code": err, "message": payload.get("error_description") or err, "log_id": payload.get("log_id")}
    code = err.get("code")
    if (code and code != "ok") or status >= 400:
        msg = err.get("message") or payload.get("error_description") or f"HTTP {status}"
        hint = ERROR_HINTS.get(code or payload.get("error", ""), "")
        raise TikTokError(f"{code or payload.get('error') or 'erreur'} : {msg}" + (f"\n  → {hint}" if hint else ""),
                          code=code, http_status=status, log_id=err.get("log_id"))
    return payload


# ─────────────────────────────── OAuth ──────────────────────────────────────

def pkce_pair():
    # TikTok desktop : code_challenge = SHA256(verifier) encodé en HEX (pas base64url)
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
    verifier = "".join(secrets.choice(alphabet) for _ in range(64))
    challenge = hashlib.sha256(verifier.encode("ascii")).hexdigest()
    return verifier, challenge


def build_auth_url(cfg, redirect_uri=None):
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(24)
    redirect = redirect_uri or cfg["redirect_uri"]
    params = {
        "client_key": cfg["client_key"],
        "scope": ",".join(cfg["scopes"]),
        "response_type": "code",
        "redirect_uri": redirect,
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    write_json(PENDING_PATH, {"state": state, "verifier": verifier, "redirect_uri": redirect,
                              "created": now_ts()}, private=True)
    return AUTH_URL + "?" + urllib.parse.urlencode(params)


def token_request(cfg, fields):
    data = urllib.parse.urlencode({"client_key": cfg["client_key"],
                                   "client_secret": cfg["client_secret"], **fields}).encode()
    status, _, body = http_request("POST", API_BASE + "/v2/oauth/token/",
                                   {"Content-Type": "application/x-www-form-urlencoded",
                                    "Cache-Control": "no-cache"}, data)
    payload = parse_api(status, body)
    if "access_token" not in payload:
        raise TikTokError(f"Réponse de jeton inattendue : {payload}")
    t = now_ts()
    return {
        "access_token": payload["access_token"],
        "refresh_token": payload.get("refresh_token"),
        "open_id": payload.get("open_id"),
        "scope": payload.get("scope", ""),
        "token_type": payload.get("token_type", "Bearer"),
        "expires_at": t + int(payload.get("expires_in", 86400)),
        "refresh_expires_at": t + int(payload.get("refresh_expires_in", 31536000)),
        "obtained_at": t,
    }


def exchange_code(cfg, code_or_url):
    pending = read_json(PENDING_PATH)
    if not pending:
        die("Aucune connexion en cours. Lancez d'abord `auth url` ou `auth login`.")
    code = code_or_url.strip()
    if code.startswith("http"):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(code).query)
        if "error" in q:
            die(f"TikTok a refusé l'autorisation : {q.get('error')[0]} {q.get('error_description', [''])[0]}")
        if q.get("state", [None])[0] != pending["state"]:
            die("Paramètre state invalide (protection CSRF). Recommencez `auth url`.")
        code = q.get("code", [""])[0]
    if not code:
        die("Code d'autorisation introuvable.")
    code = urllib.parse.unquote(code)
    tokens = token_request(cfg, {"code": code, "grant_type": "authorization_code",
                                 "redirect_uri": pending["redirect_uri"],
                                 "code_verifier": pending["verifier"]})
    write_json(TOKENS_PATH, tokens, private=True)
    try:
        os.remove(PENDING_PATH)
    except OSError:
        pass
    return tokens


def get_tokens(cfg, auto_refresh=True):
    tokens = read_json(TOKENS_PATH)
    if not tokens:
        die("Aucun compte TikTok connecté. Lancez : tiktok.py auth login")
    if auto_refresh and tokens.get("expires_at", 0) - now_ts() < 300:
        if not tokens.get("refresh_token") or tokens.get("refresh_expires_at", 0) < now_ts():
            die("Session expirée (refresh token périmé). Relancez : tiktok.py auth login")
        info("… rafraîchissement du jeton d'accès")
        new = token_request(cfg, {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]})
        write_json(TOKENS_PATH, new, private=True)
        tokens = new
    return tokens


def api(cfg, method, path, params=None, body=None):
    tokens = get_tokens(cfg)
    url = API_BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json; charset=UTF-8"
        data = json.dumps(body).encode("utf-8")
    status, _, raw = http_request(method, url, headers, data)
    try:
        return parse_api(status, raw)
    except TikTokError as e:
        if e.code == "access_token_invalid":
            # un essai de rafraîchissement forcé
            tokens["expires_at"] = 0
            write_json(TOKENS_PATH, tokens, private=True)
            tokens = get_tokens(cfg)
            headers["Authorization"] = f"Bearer {tokens['access_token']}"
            status, _, raw = http_request(method, url, headers, data)
            return parse_api(status, raw)
        raise


class _CallbackHandler(http.server.BaseHTTPRequestHandler):
    result = {}

    def do_GET(self):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        if "code" not in q and "error" not in q:
            self.send_response(404)
            self.end_headers()
            return
        _CallbackHandler.result = {k: v[0] for k, v in q.items()}
        ok = "code" in q
        html = f"""<!doctype html><meta charset=utf-8><title>TikTok × Claude</title>
<body style="background:#0b0b0f;color:#fff;font-family:system-ui;display:grid;place-items:center;height:100vh;margin:0">
<div style="text-align:center"><div style="font-size:64px">{'✅' if ok else '⚠️'}</div>
<h1 style="background:linear-gradient(90deg,#25F4EE,#FE2C55);-webkit-background-clip:text;color:transparent">
{'Compte TikTok connecté' if ok else 'Autorisation refusée'}</h1>
<p style="opacity:.7">Vous pouvez fermer cet onglet et revenir à Claude.</p></div></body>"""
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(html.encode("utf-8"))

    def log_message(self, *a):
        pass


def login_local(cfg, open_browser=True, timeout=300):
    redirect = cfg["redirect_uri"]
    parsed = urllib.parse.urlparse(redirect)
    if parsed.hostname not in ("127.0.0.1", "localhost") or not parsed.port:
        die("La connexion automatique exige une redirect_uri locale avec port, ex. " + DEFAULT_REDIRECT)
    url = build_auth_url(cfg, redirect)
    server = http.server.HTTPServer((parsed.hostname, parsed.port), _CallbackHandler)
    server.timeout = 1
    _CallbackHandler.result = {}
    info("Ouvrez ce lien pour autoriser l'accès à votre compte TikTok :\n\n  " + url + "\n")
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    deadline = time.time() + timeout
    while not _CallbackHandler.result and time.time() < deadline:
        server.handle_request()
    server.server_close()
    res = _CallbackHandler.result
    if not res:
        die("Délai dépassé sans réponse de TikTok.")
    if "error" in res:
        die(f"Autorisation refusée : {res.get('error')} {res.get('error_description', '')}")
    pending = read_json(PENDING_PATH)
    if res.get("state") != pending.get("state"):
        die("Paramètre state invalide (protection CSRF).")
    return exchange_code(cfg, res["code"])


# ───────────────────────────── commandes : auth ─────────────────────────────

def cmd_setup(args):
    cfg = load_config()
    # nettoie les espaces / retours à la ligne souvent collés avec les identifiants
    if args.client_key:
        cfg["client_key"] = "".join(args.client_key.split())
    if args.client_secret:
        cfg["client_secret"] = "".join(args.client_secret.split())
    if args.redirect_uri:
        cfg["redirect_uri"] = args.redirect_uri
    if args.scopes:
        cfg["scopes"] = [s.strip() for s in args.scopes.split(",") if s.strip()]
    write_json(CONFIG_PATH, cfg, private=True)
    out({"ok": True, "config_path": CONFIG_PATH, "redirect_uri": cfg["redirect_uri"], "scopes": cfg["scopes"]},
        f"✔ Configuration enregistrée dans {CONFIG_PATH}\n"
        f"  redirect_uri : {cfg['redirect_uri']}  (à déclarer à l'identique dans Login Kit)\n"
        f"  scopes       : {', '.join(cfg['scopes'])}")


def cmd_auth(args):
    cfg = load_config()
    require_app(cfg)
    try:
        if args.action == "login":
            tokens = login_local(cfg, open_browser=not args.no_browser, timeout=args.timeout)
            return _auth_done(cfg, tokens)
        if args.action == "url":
            url = build_auth_url(cfg)
            return out({"ok": True, "auth_url": url, "redirect_uri": cfg["redirect_uri"]},
                       "1. Ouvrez ce lien et autorisez l'app :\n\n  " + url +
                       "\n\n2. Copiez l'URL complète de la page de redirection (même si elle affiche une erreur)"
                       "\n3. Lancez : tiktok.py auth exchange \"<URL copiée>\"")
        if args.action == "exchange":
            if not args.value:
                die("Indiquez l'URL de redirection ou le code : auth exchange \"<url>\"")
            return _auth_done(cfg, exchange_code(cfg, args.value))
        if args.action == "refresh":
            tokens = read_json(TOKENS_PATH)
            if not tokens:
                die("Aucun compte connecté.")
            tokens["expires_at"] = 0
            write_json(TOKENS_PATH, tokens, private=True)
            tokens = get_tokens(cfg)
            return out({"ok": True, "expires_at": tokens["expires_at"]},
                       f"✔ Jeton rafraîchi, valable jusqu'au {fmt_date(tokens['expires_at'])}")
        if args.action == "status":
            tokens = read_json(TOKENS_PATH)
            if not tokens:
                return out({"connected": False}, "✖ Aucun compte TikTok connecté.")
            st = {
                "connected": True,
                "open_id": tokens.get("open_id"),
                "scopes": tokens.get("scope", "").split(","),
                "access_expires_at": tokens.get("expires_at"),
                "refresh_expires_at": tokens.get("refresh_expires_at"),
                "access_valid": tokens.get("expires_at", 0) > now_ts(),
                "missing_scopes": [s for s in cfg["scopes"] if s not in tokens.get("scope", "").split(",")],
            }
            txt = (f"✔ Compte connecté (open_id {st['open_id']})\n"
                   f"  Accès valable jusqu'au : {fmt_date(st['access_expires_at'])}"
                   f"{'' if st['access_valid'] else ' (expiré, sera rafraîchi automatiquement)'}\n"
                   f"  Refresh valable jusqu'au : {fmt_date(st['refresh_expires_at'])}\n"
                   f"  Scopes accordés : {', '.join(st['scopes'])}")
            if st["missing_scopes"]:
                txt += f"\n  ⚠ Scopes manquants : {', '.join(st['missing_scopes'])}"
            return out(st, txt)
        if args.action == "logout":
            tokens = read_json(TOKENS_PATH)
            if tokens:
                data = urllib.parse.urlencode({"client_key": cfg["client_key"],
                                               "client_secret": cfg["client_secret"],
                                               "token": tokens["access_token"]}).encode()
                try:
                    http_request("POST", API_BASE + "/v2/oauth/revoke/",
                                 {"Content-Type": "application/x-www-form-urlencoded"}, data, retries=1)
                except TikTokError:
                    pass
                os.remove(TOKENS_PATH)
            return out({"ok": True}, "✔ Accès révoqué et jetons supprimés.")
    except TikTokError as e:
        die(str(e), extra={"code": e.code, "log_id": e.log_id})


def _auth_done(cfg, tokens):
    try:
        user = api(cfg, "GET", "/v2/user/info/", {"fields": "open_id,display_name,username"})["data"]["user"]
    except TikTokError:
        user = {}
    name = user.get("display_name") or user.get("username") or tokens.get("open_id")
    out({"ok": True, "user": user, "scopes": tokens["scope"].split(",")},
        f"✔ Compte TikTok connecté : {name}\n  Scopes : {tokens['scope']}")


# ─────────────────────────── commandes : profil ─────────────────────────────

def fetch_user(cfg, fields=None):
    tokens = get_tokens(cfg)
    granted = tokens.get("scope", "").split(",")
    wanted = fields or USER_FIELDS
    # n'interroger que les champs couverts par les scopes accordés
    profile_fields = {"bio_description", "profile_deep_link", "is_verified", "username"}
    stats_fields = {"follower_count", "following_count", "likes_count", "video_count"}
    usable = [f for f in wanted
              if not (f in profile_fields and "user.info.profile" not in granted)
              and not (f in stats_fields and "user.info.stats" not in granted)]
    return api(cfg, "GET", "/v2/user/info/", {"fields": ",".join(usable)})["data"]["user"]


def cmd_profile(args):
    cfg = load_config()
    try:
        u = fetch_user(cfg)
    except TikTokError as e:
        die(str(e), extra={"code": e.code})
    txt = (f"👤 {u.get('display_name', '')}  @{u.get('username', '?')}"
           f"{'  ✔ vérifié' if u.get('is_verified') else ''}\n"
           f"   Bio        : {u.get('bio_description') or '—'}\n"
           f"   Abonnés    : {fmt_num(u.get('follower_count'))}\n"
           f"   Abonnements: {fmt_num(u.get('following_count'))}\n"
           f"   Likes      : {fmt_num(u.get('likes_count'))}\n"
           f"   Vidéos     : {fmt_num(u.get('video_count'))}\n"
           f"   Lien       : {u.get('profile_deep_link') or '—'}")
    out(u, txt)


# ─────────────────────────── commandes : vidéos ─────────────────────────────

def fetch_videos(cfg, limit=20):
    videos, cursor = [], None
    while len(videos) < limit:
        body = {"max_count": min(20, limit - len(videos))}
        if cursor:
            body["cursor"] = cursor
        data = api(cfg, "POST", "/v2/video/list/", {"fields": ",".join(VIDEO_FIELDS)}, body)["data"]
        batch = data.get("videos", []) or []
        videos.extend(batch)
        if not data.get("has_more") or not batch:
            break
        cursor = data.get("cursor")
    return videos[:limit]


def engagement(v):
    views = v.get("view_count") or 0
    inter = (v.get("like_count") or 0) + (v.get("comment_count") or 0) + (v.get("share_count") or 0)
    return round(100 * inter / views, 2) if views else 0.0


def video_table(videos):
    lines = [f"{'Date':<17} {'Vues':>8} {'Likes':>7} {'Com.':>6} {'Part.':>6} {'Eng.%':>6}  Titre / ID"]
    lines.append("─" * 90)
    for v in videos:
        title = (v.get("title") or v.get("video_description") or "").replace("\n", " ")
        title = (title[:38] + "…") if len(title) > 39 else title
        lines.append(f"{fmt_date(v.get('create_time')):<17} {fmt_num(v.get('view_count')):>8} "
                     f"{fmt_num(v.get('like_count')):>7} {fmt_num(v.get('comment_count')):>6} "
                     f"{fmt_num(v.get('share_count')):>6} {engagement(v):>6}  {title or v.get('id')}")
    return "\n".join(lines)


def cmd_videos(args):
    cfg = load_config()
    try:
        if args.action == "list":
            vids = fetch_videos(cfg, args.limit)
            for v in vids:
                v["engagement_rate"] = engagement(v)
            out({"count": len(vids), "videos": vids}, video_table(vids) if vids else "Aucune vidéo publique.")
        elif args.action == "get":
            if not args.ids:
                die("Indiquez au moins un ID de vidéo.")
            res = []
            for i in range(0, len(args.ids), 20):
                data = api(cfg, "POST", "/v2/video/query/", {"fields": ",".join(VIDEO_FIELDS)},
                           {"filters": {"video_ids": args.ids[i:i + 20]}})["data"]
                res.extend(data.get("videos", []))
            for v in res:
                v["engagement_rate"] = engagement(v)
            out({"count": len(res), "videos": res}, video_table(res) if res else "Aucune vidéo trouvée.")
    except TikTokError as e:
        die(str(e), extra={"code": e.code})


# ─────────────────────────── commandes : stats ──────────────────────────────

def analyze(videos, user=None):
    n = len(videos)
    tot = {k: sum((v.get(k) or 0) for v in videos)
           for k in ("view_count", "like_count", "comment_count", "share_count")}
    avg = {k: round(t / n, 1) if n else 0 for k, t in tot.items()}
    views_sorted = sorted((v.get("view_count") or 0) for v in videos)
    median_views = views_sorted[n // 2] if n else 0
    for v in videos:
        v["engagement_rate"] = engagement(v)
    top_views = sorted(videos, key=lambda v: v.get("view_count") or 0, reverse=True)[:5]
    top_eng = sorted([v for v in videos if (v.get("view_count") or 0) >= max(100, median_views * 0.2)],
                     key=lambda v: v["engagement_rate"], reverse=True)[:5]
    flops = sorted(videos, key=lambda v: v.get("view_count") or 0)[:3]

    by_day, by_hour = defaultdict(list), defaultdict(list)
    durations = defaultdict(list)
    for v in videos:
        if v.get("create_time"):
            d = dt.datetime.fromtimestamp(int(v["create_time"]))
            by_day[d.weekday()].append(v.get("view_count") or 0)
            by_hour[d.hour].append(v.get("view_count") or 0)
        dur = v.get("duration") or 0
        bucket = "<15s" if dur < 15 else "15-30s" if dur < 30 else "30-60s" if dur < 60 else "1-3min" if dur < 180 else ">3min"
        durations[bucket].append(v.get("view_count") or 0)

    def ranking(groups, label):
        return sorted(({"key": label(k), "posts": len(vals), "avg_views": round(sum(vals) / len(vals))}
                       for k, vals in groups.items()), key=lambda x: x["avg_views"], reverse=True)

    hashtags = Counter()
    tag_views = defaultdict(list)
    for v in videos:
        text = f"{v.get('title') or ''} {v.get('video_description') or ''}"
        tags = {w.strip(".,!?;:").lower() for w in text.split() if w.startswith("#") and len(w) > 1}
        for t in tags:
            hashtags[t] += 1
            tag_views[t].append(v.get("view_count") or 0)
    top_tags = sorted(({"tag": t, "uses": c, "avg_views": round(sum(tag_views[t]) / c)}
                       for t, c in hashtags.items() if c >= 2), key=lambda x: x["avg_views"], reverse=True)[:10]

    times = sorted(int(v["create_time"]) for v in videos if v.get("create_time"))
    freq = None
    if len(times) >= 2:
        span_days = max(1, (times[-1] - times[0]) / 86400)
        freq = round(len(times) / span_days * 7, 1)

    summary = {
        "videos_analyzed": n,
        "totals": tot,
        "averages": avg,
        "median_views": median_views,
        "engagement_rate_global": round(100 * (tot["like_count"] + tot["comment_count"] + tot["share_count"])
                                        / tot["view_count"], 2) if tot["view_count"] else 0,
        "posts_per_week": freq,
        "best_days": ranking(by_day, lambda k: JOURS[k]),
        "best_hours": ranking(by_hour, lambda k: f"{k:02d}h")[:6],
        "by_duration": ranking(durations, lambda k: k),
        "top_hashtags": top_tags,
        "top_by_views": [{"id": v["id"], "title": v.get("title") or v.get("video_description"),
                          "views": v.get("view_count"), "engagement_rate": v["engagement_rate"],
                          "url": v.get("share_url")} for v in top_views],
        "top_by_engagement": [{"id": v["id"], "title": v.get("title") or v.get("video_description"),
                               "views": v.get("view_count"), "engagement_rate": v["engagement_rate"],
                               "url": v.get("share_url")} for v in top_eng],
        "lowest_views": [{"id": v["id"], "title": v.get("title") or v.get("video_description"),
                          "views": v.get("view_count")} for v in flops],
    }
    if user:
        summary["account"] = {k: user.get(k) for k in ("display_name", "username", "follower_count",
                                                       "following_count", "likes_count", "video_count")}
        if user.get("follower_count"):
            summary["avg_views_per_follower"] = round(avg["view_count"] / user["follower_count"], 3)
    return summary


def summary_text(s):
    L = []
    a = s.get("account")
    if a:
        L.append(f"📊 @{a.get('username')} — {fmt_num(a.get('follower_count'))} abonnés · "
                 f"{fmt_num(a.get('likes_count'))} likes · {fmt_num(a.get('video_count'))} vidéos")
    L.append(f"Analyse des {s['videos_analyzed']} dernières vidéos")
    t, m = s["totals"], s["averages"]
    L.append(f"  Vues totales {fmt_num(t['view_count'])} · moyenne {fmt_num(m['view_count'])} · "
             f"médiane {fmt_num(s['median_views'])}")
    L.append(f"  Engagement global {s['engagement_rate_global']} % · "
             f"likes moy. {fmt_num(m['like_count'])} · com. moy. {fmt_num(m['comment_count'])} · "
             f"partages moy. {fmt_num(m['share_count'])}")
    if s.get("posts_per_week"):
        L.append(f"  Rythme : {s['posts_per_week']} publications / semaine")
    if s["best_days"]:
        L.append("  Meilleurs jours : " + ", ".join(f"{d['key']} ({fmt_num(d['avg_views'])})" for d in s["best_days"][:3]))
    if s["best_hours"]:
        L.append("  Meilleures heures : " + ", ".join(f"{h['key']} ({fmt_num(h['avg_views'])})" for h in s["best_hours"][:3]))
    if s["by_duration"]:
        L.append("  Par durée : " + ", ".join(f"{d['key']} ({fmt_num(d['avg_views'])})" for d in s["by_duration"]))
    if s["top_hashtags"]:
        L.append("  Hashtags performants : " + ", ".join(f"{h['tag']} ({fmt_num(h['avg_views'])})" for h in s["top_hashtags"][:5]))
    L.append("\n🏆 Top vues")
    for v in s["top_by_views"]:
        L.append(f"  {fmt_num(v['views']):>7} vues · {v['engagement_rate']:>5} % · {(v['title'] or v['id'])[:50]}")
    L.append("\n🔥 Top engagement")
    for v in s["top_by_engagement"]:
        L.append(f"  {v['engagement_rate']:>5} % · {fmt_num(v['views']):>7} vues · {(v['title'] or v['id'])[:50]}")
    return "\n".join(L)


def take_snapshot(cfg, limit=50):
    user = fetch_user(cfg)
    vids = fetch_videos(cfg, limit)
    snap = {
        "ts": now_ts(),
        "account": {k: user.get(k) for k in ("follower_count", "following_count", "likes_count", "video_count")},
        "videos": {v["id"]: {k: v.get(k) for k in ("view_count", "like_count", "comment_count", "share_count")}
                   for v in vids},
        "titles": {v["id"]: (v.get("title") or v.get("video_description") or "")[:80] for v in vids},
    }
    ensure_home()
    with open(HISTORY_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(snap, ensure_ascii=False) + "\n")
    return snap


def load_history():
    if not os.path.exists(HISTORY_PATH):
        return []
    with open(HISTORY_PATH, encoding="utf-8") as f:
        return [json.loads(l) for l in f if l.strip()]


def cmd_stats(args):
    cfg = load_config()
    try:
        if args.action == "summary":
            user = fetch_user(cfg)
            vids = fetch_videos(cfg, args.limit)
            s = analyze(vids, user)
            out(s, summary_text(s))
        elif args.action == "snapshot":
            snap = take_snapshot(cfg, args.limit)
            out({"ok": True, "ts": snap["ts"], "account": snap["account"], "videos": len(snap["videos"])},
                f"✔ Instantané enregistré ({len(snap['videos'])} vidéos, "
                f"{fmt_num(snap['account'].get('follower_count'))} abonnés) → {HISTORY_PATH}")
        elif args.action == "growth":
            hist = load_history()
            if not hist:
                die("Pas encore d'historique. Lancez `stats snapshot` (idéalement chaque jour via une tâche planifiée).")
            current = take_snapshot(cfg, args.limit) if not args.offline else hist[-1]
            hist = load_history()
            cutoff = current["ts"] - args.days * 86400
            previous = [h for h in hist if h["ts"] < current["ts"]]
            if not previous:
                die("Il faut au moins deux instantanés espacés dans le temps.")
            older = [h for h in previous if h["ts"] <= cutoff] or [previous[0]]
            base = older[-1]
            if base["ts"] == current["ts"]:
                die("Il faut au moins deux instantanés espacés dans le temps.")
            span = (current["ts"] - base["ts"]) / 86400
            delta = {k: (current["account"].get(k) or 0) - (base["account"].get(k) or 0) for k in current["account"]}
            vid_delta = []
            for vid, now_s in current["videos"].items():
                before = base["videos"].get(vid)
                gained = (now_s.get("view_count") or 0) - ((before or {}).get("view_count") or 0)
                vid_delta.append({"id": vid, "title": current["titles"].get(vid, ""), "new_views": gained,
                                  "is_new": before is None})
            vid_delta.sort(key=lambda x: x["new_views"], reverse=True)
            res = {"from": base["ts"], "to": current["ts"], "days": round(span, 1), "account_delta": delta,
                   "followers_per_day": round(delta.get("follower_count", 0) / span, 1) if span else None,
                   "top_movers": vid_delta[:10], "points": [
                       {"ts": h["ts"], "followers": h["account"].get("follower_count"),
                        "likes": h["account"].get("likes_count")} for h in hist]}
            txt = [f"📈 Croissance sur {res['days']} jours ({fmt_date(base['ts'])} → {fmt_date(current['ts'])})",
                   f"  Abonnés : {delta.get('follower_count', 0):+,} ({res['followers_per_day']:+}/jour)".replace(",", " "),
                   f"  Likes   : {delta.get('likes_count', 0):+,}".replace(",", " "),
                   f"  Vidéos  : {delta.get('video_count', 0):+}", "", "  Vidéos qui ont le plus progressé :"]
            for v in res["top_movers"][:5]:
                txt.append(f"   +{fmt_num(v['new_views']):>7} vues {'🆕' if v['is_new'] else '  '} {v['title'][:50] or v['id']}")
            out(res, "\n".join(txt))
        elif args.action == "export":
            vids = fetch_videos(cfg, args.limit)
            path = os.path.abspath(args.output or f"tiktok_stats_{dt.date.today().isoformat()}.csv")
            cols = ["id", "create_time", "date", "title", "duration", "view_count", "like_count",
                    "comment_count", "share_count", "engagement_rate", "share_url"]
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore", delimiter=";")
                w.writeheader()
                for v in vids:
                    row = dict(v)
                    row["date"] = fmt_date(v.get("create_time"))
                    row["title"] = (v.get("title") or v.get("video_description") or "").replace("\n", " ")
                    row["engagement_rate"] = engagement(v)
                    w.writerow(row)
            out({"ok": True, "path": path, "rows": len(vids)}, f"✔ {len(vids)} vidéos exportées → {path}")
    except TikTokError as e:
        die(str(e), extra={"code": e.code})


# ────────────────────────── commandes : publication ─────────────────────────

def creator_info(cfg):
    return api(cfg, "POST", "/v2/post/publish/creator_info/query/", body={})["data"]


def cmd_creator_info(args):
    cfg = load_config()
    try:
        ci = creator_info(cfg)
    except TikTokError as e:
        die(str(e), extra={"code": e.code})
    out(ci, f"🎬 Créateur : {ci.get('creator_nickname')} (@{ci.get('creator_username')})\n"
            f"  Confidentialités autorisées : {', '.join(ci.get('privacy_level_options', []))}\n"
            f"  Durée max vidéo : {ci.get('max_video_post_duration_sec')} s\n"
            f"  Commentaires désactivés sur le compte : {ci.get('comment_disabled')}\n"
            f"  Duo désactivé : {ci.get('duet_disabled')} · Collage désactivé : {ci.get('stitch_disabled')}")


def probe_video(path):
    """Renvoie durée (s), largeur, hauteur, fps via ffprobe si disponible."""
    if not shutil.which("ffprobe"):
        return None
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                            "stream=width,height,r_frame_rate:format=duration", "-of", "json", path],
                           capture_output=True, text=True, timeout=30)
        d = json.loads(r.stdout)
        st = (d.get("streams") or [{}])[0]
        num, _, den = (st.get("r_frame_rate") or "0/1").partition("/")
        fps = float(num) / float(den or 1) if float(den or 1) else 0
        return {"duration": float(d.get("format", {}).get("duration", 0)), "width": st.get("width"),
                "height": st.get("height"), "fps": round(fps, 2)}
    except Exception:
        return None


def build_title(title, cfg, no_default_tags=False):
    title = (title or "").strip()
    tags = [] if no_default_tags else cfg["defaults"].get("hashtags") or []
    extra = [t if t.startswith("#") else "#" + t for t in tags if ("#" + t.lstrip("#")).lower() not in title.lower()]
    full = (title + " " + " ".join(extra)).strip()
    if len(full.encode("utf-16-le")) // 2 > 2200:
        die("Légende trop longue (2200 caractères max).")
    return full


def chunk_plan(size, chunk_size):
    if size <= 0:
        die("Fichier vide.")
    if size > MAX_VIDEO_BYTES:
        die("Vidéo trop lourde (4 Go max).")
    if size < MIN_CHUNK or size <= MAX_CHUNK:
        return size, 1   # un seul morceau : chunk_size doit alors être égal à la taille exacte du fichier
    chunk_size = max(MIN_CHUNK, min(MAX_CHUNK, chunk_size))
    count = size // chunk_size  # arrondi inférieur, le dernier chunk absorbe le reste
    if size - chunk_size * (count - 1) > 128 * MB:  # le dernier chunk ne doit pas dépasser 128 Mo
        count += 1
    count = max(1, min(1000, count))
    if count == 1:
        return size, 1
    return chunk_size, count


def upload_file(upload_url, path, size, chunk_size, count, mime):
    with open(path, "rb") as f:
        for i in range(count):
            start = i * chunk_size
            end = size - 1 if i == count - 1 else start + chunk_size - 1
            f.seek(start)
            data = f.read(end - start + 1)
            headers = {"Content-Type": mime, "Content-Length": str(len(data)),
                       "Content-Range": f"bytes {start}-{end}/{size}"}
            status, _, body = http_request("PUT", upload_url, headers, data, timeout=600)
            if status not in (200, 201, 206):
                raise TikTokError(f"Échec de l'envoi du morceau {i + 1}/{count} (HTTP {status}) : {body[:200]!r}")
            info(f"  ↑ morceau {i + 1}/{count} envoyé ({math.floor(100 * (end + 1) / size)} %)")


def fetch_status(cfg, publish_id):
    return api(cfg, "POST", "/v2/post/publish/status/fetch/", body={"publish_id": publish_id})["data"]


def wait_status(cfg, publish_id, timeout=600):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        st = fetch_status(cfg, publish_id)
        s = st.get("status")
        if s != last:
            info(f"  … statut : {s}")
            last = s
        if s in ("PUBLISH_COMPLETE", "SEND_TO_USER_INBOX", "FAILED"):
            return st
        time.sleep(5)
    return {"status": "TIMEOUT", "publish_id": publish_id}


def resolve_post_settings(cfg, args, ci):
    d = cfg["defaults"]
    privacy = normalize_privacy(args.privacy) or d.get("privacy_level")
    options = ci.get("privacy_level_options") or []
    if not privacy:
        die("Confidentialité non précisée. Options autorisées pour ce compte : " + ", ".join(options) +
            ". Utilisez --privacy (TikTok exige un choix explicite de l'utilisateur).",
            extra={"privacy_level_options": options})
    if options and privacy not in options:
        raise TikTokError(f"privacy_level_option_mismatch : {privacy} non autorisée pour ce compte. "
                          f"Options : {', '.join(options)}", code="privacy_level_option_mismatch")
    def flag(name, account_disabled_key):
        v = getattr(args, name, None)
        val = d.get(name, False) if v is None else v
        return True if ci.get(account_disabled_key) else bool(val)
    return {
        "privacy_level": privacy,
        "disable_comment": flag("disable_comment", "comment_disabled"),
        "disable_duet": flag("disable_duet", "duet_disabled"),
        "disable_stitch": flag("disable_stitch", "stitch_disabled"),
        "brand_content_toggle": bool(args.brand_content if args.brand_content is not None else d.get("brand_content_toggle")),
        "brand_organic_toggle": bool(args.brand_organic if args.brand_organic is not None else d.get("brand_organic_toggle")),
        "is_aigc": bool(args.aigc if args.aigc is not None else d.get("is_aigc")),
    }


def post_video(cfg, args):
    source = args.source
    is_url = source.startswith("http://") or source.startswith("https://")
    if not is_url:
        source = os.path.abspath(os.path.expanduser(source))
        if not os.path.isfile(source):
            die(f"Fichier introuvable : {source}")
    ci = {} if args.draft else creator_info(cfg)
    report = {"mode": "draft" if args.draft else "direct", "source": source}

    if not is_url:
        size = os.path.getsize(source)
        ext = os.path.splitext(source)[1].lower()
        mime = {".mp4": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm"}.get(ext)
        if not mime:
            die("Format non supporté : utilisez .mp4, .mov ou .webm")
        meta = probe_video(source)
        report["file"] = {"bytes": size, **(meta or {})}
        if meta and ci.get("max_video_post_duration_sec") and meta["duration"] > ci["max_video_post_duration_sec"]:
            die(f"Vidéo de {meta['duration']:.0f}s : dépasse la limite du compte "
                f"({ci['max_video_post_duration_sec']}s).")
        chunk_size, count = chunk_plan(size, int(cfg["defaults"].get("chunk_size_mb", 10) * MB))
        source_info = {"source": "FILE_UPLOAD", "video_size": size, "chunk_size": chunk_size,
                       "total_chunk_count": count}
    else:
        source_info = {"source": "PULL_FROM_URL", "video_url": source}

    settings = None
    if not args.draft:
        try:
            settings = resolve_post_settings(cfg, args, ci)
        except TikTokError as e:
            if not getattr(args, "fallback_draft", False):
                raise
            info(f"… {e} → envoi en brouillon")
            args.draft = True
            report["mode"] = "draft"
            report["fallback_from"] = e.code
        report["privacy_level_options"] = ci.get("privacy_level_options")
    if args.draft:
        endpoint = "/v2/post/publish/inbox/video/init/"
        body = {"source_info": source_info}
    else:
        post_info = {"title": build_title(args.title, cfg, args.no_default_tags), **settings}
        if args.cover_ms is not None:
            post_info["video_cover_timestamp_ms"] = int(args.cover_ms)
        endpoint = "/v2/post/publish/video/init/"
        body = {"post_info": post_info, "source_info": source_info}
        report["post_info"] = post_info
        report["creator"] = ci.get("creator_username")

    if args.dry_run:
        report["dry_run"] = True
        report["request"] = {"endpoint": endpoint, "body": body}
        return report

    try:
        data = api(cfg, "POST", endpoint, body=body)["data"]
    except TikTokError as e:
        fallback_codes = ("unaudited_client_can_only_post_to_private_accounts", "privacy_level_option_mismatch")
        if getattr(args, "fallback_draft", False) and not args.draft and e.code in fallback_codes:
            info(f"… publication directe refusée ({e.code}), envoi en brouillon à la place")
            endpoint = "/v2/post/publish/inbox/video/init/"
            body = {"source_info": source_info}
            report["mode"] = "draft"
            report["fallback_from"] = e.code
            data = api(cfg, "POST", endpoint, body=body)["data"]
        else:
            raise
    publish_id = data["publish_id"]
    report["publish_id"] = publish_id
    if not is_url:
        info(f"Envoi de la vidéo ({fmt_num(size)} octets, {count} morceau(x))…")
        upload_file(data["upload_url"], source, size, chunk_size, count, mime)
    if args.wait:
        report["status"] = wait_status(cfg, publish_id)
    return report


def post_photos(cfg, args):
    urls = args.urls
    if not 1 <= len(urls) <= 35:
        die("Entre 1 et 35 images (URLs https sur un domaine vérifié).")
    for u in urls:
        if not u.startswith("https://"):
            die(f"Les photos doivent être des URLs https sur un domaine vérifié : {u}")
    post_info = {"title": (args.title or "")[:90], "description": build_title(args.description, cfg, args.no_default_tags)}
    if args.draft:
        mode = "MEDIA_UPLOAD"
    else:
        mode = "DIRECT_POST"
        ci = creator_info(cfg)
        s = resolve_post_settings(cfg, args, ci)
        post_info.update({"privacy_level": s["privacy_level"], "disable_comment": s["disable_comment"],
                          "auto_add_music": bool(args.auto_music),
                          "brand_content_toggle": s["brand_content_toggle"],
                          "brand_organic_toggle": s["brand_organic_toggle"]})
    body = {"post_info": post_info, "source_info": {"source": "PULL_FROM_URL", "photo_cover_index": args.cover_index,
                                                    "photo_images": urls},
            "post_mode": mode, "media_type": "PHOTO"}
    report = {"mode": mode, "request": body}
    if args.dry_run:
        report["dry_run"] = True
        return report
    data = api(cfg, "POST", "/v2/post/publish/content/init/", body=body)["data"]
    report["publish_id"] = data["publish_id"]
    if args.wait:
        report["status"] = wait_status(cfg, data["publish_id"])
    return report


def post_report_text(r):
    if r.get("dry_run"):
        return "🧪 Simulation (rien n'a été publié) :\n" + json.dumps(r, ensure_ascii=False, indent=2)
    st = (r.get("status") or {}).get("status")
    lines = [f"✔ Envoyé à TikTok (publish_id {r.get('publish_id')})"]
    if r.get("mode") in ("draft", "MEDIA_UPLOAD"):
        lines.append("  Mode brouillon : une notification arrive dans la boîte de réception TikTok pour finaliser.")
    if st:
        lines.append(f"  Statut final : {st}")
        ids = (r.get("status") or {}).get("publicaly_available_post_id") or []
        if ids:
            lines.append(f"  ID public : {ids[0]}")
        if st == "FAILED":
            lines.append(f"  Raison : {(r.get('status') or {}).get('fail_reason')}")
    else:
        lines.append("  Suivi : tiktok.py post status " + str(r.get("publish_id")) + " --wait")
    return "\n".join(lines)


def cmd_post(args):
    cfg = load_config()
    try:
        if args.kind == "video":
            r = post_video(cfg, args)
            out(r, post_report_text(r))
        elif args.kind == "photos":
            r = post_photos(cfg, args)
            out(r, post_report_text(r))
        elif args.kind == "status":
            st = wait_status(cfg, args.publish_id) if args.wait else fetch_status(cfg, args.publish_id)
            out(st, f"Statut : {st.get('status')}"
                    + (f" · raison : {st.get('fail_reason')}" if st.get("fail_reason") else "")
                    + (f" · ID public : {st['publicaly_available_post_id'][0]}"
                       if st.get("publicaly_available_post_id") else ""))
    except TikTokError as e:
        die(str(e), extra={"code": e.code, "log_id": e.log_id})


# ───────────────────────── commandes : file d'attente ───────────────────────

def load_queue():
    return read_json(QUEUE_PATH, []) or []


def cmd_queue(args):
    cfg = load_config()
    q = load_queue()
    if args.action == "add":
        try:
            when = parse_when(args.when)
        except ValueError as e:
            die(str(e))
        src = args.source if args.source.startswith("http") else os.path.abspath(os.path.expanduser(args.source))
        if not src.startswith("http") and not os.path.isfile(src):
            die(f"Fichier introuvable : {src}")
        item = {"id": secrets.token_hex(4), "source": src, "title": args.title or "",
                "privacy": normalize_privacy(args.privacy) or cfg["defaults"].get("privacy_level"),
                "disable_comment": args.disable_comment, "disable_duet": args.disable_duet,
                "disable_stitch": args.disable_stitch, "aigc": args.aigc, "draft": args.draft,
                "cover_ms": args.cover_ms, "when": when, "status": "pending", "created": now_ts(),
                "fallback_draft": bool(args.fallback_draft)}
        if not item["draft"] and not item["privacy"]:
            die("Précisez --privacy pour une publication directe planifiée.")
        q.append(item)
        write_json(QUEUE_PATH, q)
        out(item, f"✔ Planifié [{item['id']}] pour le {fmt_date(when)} : {item['title'][:60] or src}")
    elif args.action == "list":
        items = q if args.all else [i for i in q if i["status"] == "pending"]
        items.sort(key=lambda i: i["when"])
        if not items:
            return out({"items": []}, "File d'attente vide.")
        txt = [f"{'ID':<9} {'Quand':<17} {'Statut':<10} {'Mode':<7} Titre"]
        for i in items:
            txt.append(f"{i['id']:<9} {fmt_date(i['when']):<17} {i['status']:<10} "
                       f"{'brouil.' if i['draft'] else 'direct':<7} {(i['title'] or i['source'])[:50]}")
        out({"items": items}, "\n".join(txt))
    elif args.action == "remove":
        before = len(q)
        q = [i for i in q if i["id"] != args.item_id]
        write_json(QUEUE_PATH, q)
        out({"ok": before != len(q)}, "✔ Retiré." if before != len(q) else "ID introuvable.")
    elif args.action == "retry":
        n = 0
        for i in q:
            if i["status"] == "failed" and (not args.source or i["id"] == args.source):
                i["status"] = "pending"
                i["when"] = now_ts()
                i.pop("error", None)
                n += 1
        write_json(QUEUE_PATH, q)
        out({"ok": True, "requeued": n}, f"✔ {n} publication(s) remise(s) en file.")
    elif args.action == "run":
        global RAISE_ON_DIE
        RAISE_ON_DIE = True
        due = [i for i in q if i["status"] == "pending" and i["when"] <= now_ts()]
        results = []
        for item in sorted(due, key=lambda i: i["when"]):
            ns = argparse.Namespace(source=item["source"], title=item["title"], privacy=item["privacy"],
                                    disable_comment=item["disable_comment"], disable_duet=item["disable_duet"],
                                    disable_stitch=item["disable_stitch"], brand_content=None, brand_organic=None,
                                    aigc=item["aigc"], cover_ms=item.get("cover_ms"), draft=item["draft"],
                                    no_default_tags=False, dry_run=args.dry_run, wait=True,
                                    fallback_draft=item.get("fallback_draft", False))
            try:
                r = post_video(cfg, ns)
                if not args.dry_run:
                    st = (r.get("status") or {}).get("status")
                    item["status"] = "failed" if st == "FAILED" else "done"
                    item["publish_id"] = r.get("publish_id")
                    item["mode"] = r.get("mode")
                    item["result"] = st
                results.append({"id": item["id"], "ok": True, "result": r})
            except TikTokError as e:
                item["status"] = "failed"
                item["error"] = str(e)
                results.append({"id": item["id"], "ok": False, "error": str(e)})
            item["ran_at"] = now_ts()
            write_json(QUEUE_PATH, q)
            if e_rate_limited(results):
                break
            time.sleep(12)  # respecte la limite de 6 requêtes/min
        out({"ran": len(results), "results": results},
            f"✔ {len(results)} publication(s) traitée(s)." if results else "Aucune publication à échéance.")


def e_rate_limited(results):
    last = results[-1] if results else {}
    return "rate_limit" in (last.get("error") or "") or "spam_risk" in (last.get("error") or "")


# ─────────────────────────── commandes : config ─────────────────────────────

def cmd_config(args):
    cfg = load_config()
    if args.action == "show":
        safe = json.loads(json.dumps(cfg))
        if safe.get("client_secret"):
            safe["client_secret"] = safe["client_secret"][:4] + "…" + "*" * 8
        safe["data_dir"] = HOME
        return out(safe)
    if args.action == "set":
        key, val = args.key, args.value
        d = cfg["defaults"]
        if key not in d:
            die(f"Clé inconnue. Clés : {', '.join(d)}")
        if key == "privacy_level":
            d[key] = None if val.lower() in ("none", "aucun", "") else normalize_privacy(val)
        elif key == "hashtags":
            d[key] = [t.strip().lstrip("#") for t in val.replace(" ", ",").split(",") if t.strip()]
        elif key == "chunk_size_mb":
            d[key] = max(5, min(64, int(val)))
        else:
            d[key] = val.lower() in ("1", "true", "oui", "yes", "on", "vrai")
        write_json(CONFIG_PATH, cfg, private=True)
        return out({"ok": True, key: d[key]}, f"✔ {key} = {d[key]}")
    if args.action == "reset":
        cfg["defaults"] = json.loads(json.dumps(DEFAULT_CONFIG["defaults"]))
        write_json(CONFIG_PATH, cfg, private=True)
        return out({"ok": True}, "✔ Réglages par défaut réinitialisés.")


def cmd_doctor(args):
    """Diagnostic complet : config, jetons, réseau, scopes, droits de publication."""
    cfg = load_config()
    checks = []
    def add(name, ok, detail=""):
        checks.append({"check": name, "ok": ok, "detail": detail})
    add("Python ≥ 3.8", sys.version_info >= (3, 8), sys.version.split()[0])
    add("App configurée (client_key/secret)", bool(cfg.get("client_key") and cfg.get("client_secret")), CONFIG_PATH)
    add("ffprobe (vérif. vidéo, optionnel)", bool(shutil.which("ffprobe")), shutil.which("ffprobe") or "non installé")
    try:
        socket.create_connection((urllib.parse.urlparse(API_BASE).hostname,
                                  urllib.parse.urlparse(API_BASE).port or 443), timeout=5).close()
        add("Accès réseau à l'API TikTok", True, API_BASE)
    except OSError as e:
        add("Accès réseau à l'API TikTok", False, f"{e} — autorisez open.tiktokapis.com")
    tokens = read_json(TOKENS_PATH)
    add("Compte connecté", bool(tokens), tokens.get("open_id") if tokens else "lancez `auth login`")
    if tokens and cfg.get("client_key"):
        granted = tokens.get("scope", "").split(",")
        missing = [s for s in cfg["scopes"] if s not in granted]
        add("Scopes accordés", not missing, "manquants : " + ", ".join(missing) if missing else ", ".join(granted))
        try:
            fetch_user(cfg, ["open_id", "display_name"])
            add("Appel /user/info", True)
        except (TikTokError, SystemExit) as e:
            add("Appel /user/info", False, str(e))
        if "video.publish" in granted:
            try:
                ci = creator_info(cfg)
                add("Droits de publication", True, "confidentialités : " + ", ".join(ci.get("privacy_level_options", [])))
            except (TikTokError, SystemExit) as e:
                add("Droits de publication", False, str(e))
    txt = "\n".join(f"{'✔' if c['ok'] else '✖'} {c['check']}" + (f" — {c['detail']}" if c["detail"] else "")
                    for c in checks)
    out({"checks": checks, "all_ok": all(c["ok"] for c in checks if "optionnel" not in c["check"])}, txt)


# ──────────────────────────────── main ──────────────────────────────────────

def tri(p, name, help_on, help_off):
    g = p.add_mutually_exclusive_group()
    g.add_argument(f"--{name}", dest=name.replace("-", "_"), action="store_true", default=None, help=help_on)
    g.add_argument(f"--no-{name}", dest=name.replace("-", "_"), action="store_false", help=help_off)


def build_parser():
    p = argparse.ArgumentParser(prog="tiktok.py", description="Gérer un compte TikTok depuis Claude.")
    p.add_argument("--json", action="store_true", help="sortie JSON")
    p.add_argument("--version", action="version", version=VERSION)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("setup", help="enregistrer les identifiants de l'app TikTok")
    s.add_argument("--client-key")
    s.add_argument("--client-secret")
    s.add_argument("--redirect-uri")
    s.add_argument("--scopes", help="liste séparée par des virgules")
    s.set_defaults(func=cmd_setup)

    a = sub.add_parser("auth", help="connexion / jetons")
    a.add_argument("action", choices=["login", "url", "exchange", "refresh", "status", "logout"])
    a.add_argument("value", nargs="?", help="URL de redirection ou code (pour exchange)")
    a.add_argument("--no-browser", action="store_true")
    a.add_argument("--timeout", type=int, default=300)
    a.set_defaults(func=cmd_auth)

    pr = sub.add_parser("profile", help="profil et stats du compte")
    pr.set_defaults(func=cmd_profile)

    v = sub.add_parser("videos", help="lister / interroger les vidéos")
    v.add_argument("action", choices=["list", "get"])
    v.add_argument("ids", nargs="*")
    v.add_argument("--limit", type=int, default=20)
    v.set_defaults(func=cmd_videos)

    st = sub.add_parser("stats", help="analyses de performance")
    st.add_argument("action", choices=["summary", "snapshot", "growth", "export"])
    st.add_argument("--limit", type=int, default=50, help="nombre de vidéos récentes analysées")
    st.add_argument("--days", type=int, default=7, help="période pour growth")
    st.add_argument("--offline", action="store_true", help="growth sans nouvel appel API")
    st.add_argument("-o", "--output", help="chemin du CSV (export)")
    st.set_defaults(func=cmd_stats)

    ci = sub.add_parser("creator-info", help="droits de publication du compte")
    ci.set_defaults(func=cmd_creator_info)

    po = sub.add_parser("post", help="publier")
    psub = po.add_subparsers(dest="kind", required=True)

    def common(pp):
        pp.add_argument("--privacy", help="PUBLIC_TO_EVERYONE | MUTUAL_FOLLOW_FRIENDS | FOLLOWER_OF_CREATOR | SELF_ONLY "
                                          "(ou public/amis/abonnes/prive)")
        tri(pp, "disable-comment", "désactiver les commentaires", "autoriser les commentaires")
        tri(pp, "brand-content", "contenu sponsorisé (partenariat payant)", "")
        tri(pp, "brand-organic", "promotion de votre propre marque", "")
        pp.add_argument("--draft", action="store_true", help="envoyer en brouillon (boîte de réception TikTok)")
        pp.add_argument("--no-default-tags", action="store_true", help="ne pas ajouter les hashtags par défaut")
        pp.add_argument("--dry-run", action="store_true", help="simuler sans publier")
        pp.add_argument("--wait", action="store_true", help="attendre le statut final")

    pv = psub.add_parser("video", help="publier une vidéo (fichier local ou URL https)")
    pv.add_argument("source")
    pv.add_argument("--title", default="", help="légende (hashtags et @mentions inclus)")
    tri(pv, "disable-duet", "désactiver le duo", "autoriser le duo")
    tri(pv, "disable-stitch", "désactiver le collage", "autoriser le collage")
    tri(pv, "aigc", "marquer comme contenu généré par IA", "")
    pv.add_argument("--cover-ms", type=int, help="image de couverture (ms)")
    pv.add_argument("--fallback-draft", action="store_true",
                    help="si TikTok refuse la publication directe (app non auditée), envoyer en brouillon")
    common(pv)

    pp = psub.add_parser("photos", help="publier un carrousel photo (URLs https)")
    pp.add_argument("urls", nargs="+")
    pp.add_argument("--title", default="", help="titre (90 car. max)")
    pp.add_argument("--description", default="", help="description (hashtags inclus)")
    pp.add_argument("--cover-index", type=int, default=0)
    pp.add_argument("--auto-music", action="store_true")
    pp.set_defaults(aigc=None)
    common(pp)

    ps = psub.add_parser("status", help="suivre une publication")
    ps.add_argument("publish_id")
    ps.add_argument("--wait", action="store_true")
    po.set_defaults(func=cmd_post)

    q = sub.add_parser("queue", help="publications planifiées")
    q.add_argument("action", choices=["add", "list", "remove", "run", "retry"])
    q.add_argument("source", nargs="?", help="fichier/URL (add) ou ID (remove)")
    q.add_argument("--when", help="'2026-12-24 18:00' ou '+2h'")
    q.add_argument("--title", default="")
    q.add_argument("--privacy")
    q.add_argument("--disable-comment", action="store_true", default=None)
    q.add_argument("--disable-duet", action="store_true", default=None)
    q.add_argument("--disable-stitch", action="store_true", default=None)
    q.add_argument("--aigc", action="store_true", default=None)
    q.add_argument("--cover-ms", type=int)
    q.add_argument("--draft", action="store_true")
    q.add_argument("--fallback-draft", action="store_true", help="brouillon si la publication directe est refusée")
    q.add_argument("--all", action="store_true", help="afficher aussi les publications passées")
    q.add_argument("--dry-run", action="store_true")
    q.set_defaults(func=cmd_queue)

    c = sub.add_parser("config", help="réglages par défaut de publication")
    c.add_argument("action", choices=["show", "set", "reset"])
    c.add_argument("key", nargs="?")
    c.add_argument("value", nargs="?")
    c.set_defaults(func=cmd_config)

    d = sub.add_parser("doctor", help="diagnostic de l'installation")
    d.set_defaults(func=cmd_doctor)
    return p


def main(argv=None):
    global JSON_MODE
    parser = build_parser()
    args = parser.parse_args(argv)
    JSON_MODE = args.json
    if args.cmd == "queue":
        if args.action == "add" and (not args.source or not args.when):
            die("queue add <fichier|url> --when '2026-12-24 18:00' [--title …] [--privacy …]")
        if args.action == "remove":
            if not args.source:
                die("queue remove <id>")
            args.item_id = args.source
    if args.cmd == "config" and args.action == "set" and (args.key is None or args.value is None):
        die("config set <clé> <valeur>")
    try:
        args.func(args)
    except KeyboardInterrupt:
        die("Interrompu.", 130)
    except TikTokError as e:
        die(str(e), extra={"code": e.code})


if __name__ == "__main__":
    main()
