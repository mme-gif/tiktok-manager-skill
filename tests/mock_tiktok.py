#!/usr/bin/env python3
"""Faux serveur d'API TikTok pour tester tiktok.py hors ligne.
Usage : python tests/mock_tiktok.py 8799   puis   TIKTOK_API_BASE=http://127.0.0.1:8799 python tiktok.py ...
"""
import json
import sys
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8799
STATE = {"uploads": {}, "status_calls": 0}
NOW = int(time.time())
VIDEOS = [
    {"id": str(7000 + i), "title": f"Vidéo test {i} #reels #fyp" + (" #astuce" if i % 2 else ""),
     "video_description": "", "create_time": NOW - i * 86400 - (i % 5) * 3600, "duration": 10 + i * 7,
     "cover_image_url": "", "share_url": f"https://www.tiktok.com/@test/video/{7000 + i}", "embed_link": "",
     "view_count": 1000 * (25 - i) + (i % 3) * 5000, "like_count": 80 * (25 - i), "comment_count": 5 * i,
     "share_count": 3 * (25 - i)} for i in range(25)
]


def ok(data):
    return {"data": data, "error": {"code": "ok", "message": "", "log_id": "mock"}}


class H(BaseHTTPRequestHandler):
    def _send(self, code, payload):
        b = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n)

    def _auth(self):
        if self.headers.get("Authorization") != "Bearer act.mock":
            self._send(401, {"error": {"code": "access_token_invalid", "message": "bad token", "log_id": "x"}})
            return False
        return True

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path == "/v2/user/info/":
            if not self._auth():
                return
            return self._send(200, ok({"user": {"open_id": "oid", "display_name": "Maxime Test", "username": "maxtest",
                                                "bio_description": "bio", "is_verified": False,
                                                "follower_count": 12345 + STATE["status_calls"],
                                                "following_count": 10, "likes_count": 98765, "video_count": 25,
                                                "profile_deep_link": "https://vm.tiktok.com/x"}}))
        self._send(404, {})

    def do_PUT(self):
        u = urllib.parse.urlparse(self.path)
        data = self._body()
        rng = self.headers.get("Content-Range")
        pid = u.path.rsplit("/", 1)[-1]
        STATE["uploads"].setdefault(pid, []).append((rng, len(data)))
        total = int(rng.split("/")[1])
        end = int(rng.split(" ")[1].split("-")[1].split("/")[0])
        self.send_response(201 if end + 1 == total else 206)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        raw = self._body()
        if u.path == "/v2/oauth/token/":
            f = urllib.parse.parse_qs(raw.decode())
            if f.get("grant_type") == ["authorization_code"] and f.get("code") == ["goodcode"] and f.get("code_verifier"):
                pass
            elif f.get("grant_type") == ["refresh_token"] and f.get("refresh_token") == ["rft.mock"]:
                pass
            else:
                return self._send(400, {"error": "invalid_grant", "error_description": "bad"})
            return self._send(200, {"access_token": "act.mock", "refresh_token": "rft.mock", "open_id": "oid",
                                    "expires_in": 86400, "refresh_expires_in": 31536000, "token_type": "Bearer",
                                    "scope": "user.info.basic,user.info.profile,user.info.stats,video.list,video.upload,video.publish"})
        if u.path == "/v2/oauth/revoke/":
            return self._send(200, {})
        if not self._auth():
            return
        body = json.loads(raw or b"{}")
        if u.path == "/v2/video/list/":
            cur = int(body.get("cursor") or 0)
            n = body.get("max_count", 20)
            batch = VIDEOS[cur:cur + n]
            return self._send(200, ok({"videos": batch, "cursor": cur + len(batch), "has_more": cur + len(batch) < len(VIDEOS)}))
        if u.path == "/v2/video/query/":
            ids = body["filters"]["video_ids"]
            return self._send(200, ok({"videos": [v for v in VIDEOS if v["id"] in ids]}))
        if u.path == "/v2/post/publish/creator_info/query/":
            return self._send(200, ok({"creator_username": "maxtest", "creator_nickname": "Maxime Test",
                                       "privacy_level_options": ["PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "SELF_ONLY"],
                                       "comment_disabled": False, "duet_disabled": True, "stitch_disabled": False,
                                       "max_video_post_duration_sec": 600}))
        if u.path == "/v2/post/publish/video/init/" and "UNAUDITED" in body.get("post_info", {}).get("title", ""):
            return self._send(403, {"error": {"code": "unaudited_client_can_only_post_to_private_accounts",
                                              "message": "unaudited", "log_id": "x"}})
        if u.path in ("/v2/post/publish/video/init/", "/v2/post/publish/inbox/video/init/"):
            si = body["source_info"]
            if si["source"] == "FILE_UPLOAD":
                assert si["chunk_size"] * (si["total_chunk_count"] - 1) < si["video_size"]
            STATE["last_init"] = body
            pid = f"v_pub_file~{len(STATE['uploads'])}"
            STATE["uploads"][pid] = []
            return self._send(200, ok({"publish_id": pid, "upload_url": f"http://127.0.0.1:{PORT}/upload/{pid}"}))
        if u.path == "/v2/post/publish/content/init/":
            STATE["last_init"] = body
            return self._send(200, ok({"publish_id": "p_pub_url~1"}))
        if u.path == "/v2/post/publish/status/fetch/":
            STATE["status_calls"] += 1
            st = "PROCESSING_UPLOAD" if STATE["status_calls"] % 2 else "PUBLISH_COMPLETE"
            d = {"status": st}
            if st == "PUBLISH_COMPLETE":
                d["publicaly_available_post_id"] = [7999]
            return self._send(200, ok(d))
        if u.path == "/_state":
            return self._send(200, {"uploads": STATE["uploads"], "last_init": STATE.get("last_init")})
        self._send(404, {})

    def log_message(self, *a):
        pass


HTTPServer(("127.0.0.1", PORT), H).serve_forever()
