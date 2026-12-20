---
name: tiktok-manager
description: Relie un compte TikTok à Claude via l'API officielle TikTok (Login Kit + Content Posting API + Display API) pour publier des vidéos et carrousels photo, planifier des publications, suivre et analyser les statistiques (vues, likes, abonnés, engagement, meilleurs horaires, croissance) et gérer les réglages de publication. À utiliser dès que l'utilisateur parle de son compte TikTok, de poster/programmer une vidéo ou un reel sur TikTok, de ses stats ou performances TikTok, de ses abonnés, de connecter TikTok, ou d'automatiser sa chaîne TikTok — même s'il ne nomme pas le skill.
---

# TikTok Manager

Ce skill pilote un compte TikTok à travers un seul script Python sans dépendance : `scripts/tiktok.py`.
Toutes les actions passent par l'API officielle de TikTok for Developers, avec l'app que l'utilisateur a
créée lui-même. Il n'y a ni scraping ni automatisation de navigateur : c'est ce qui garde le compte en
règle avec les conditions de TikTok.

Lance toujours le script avec `--json` quand tu dois lire le résultat (la sortie texte sert à
l'utilisateur dans un terminal) :

```bash
python3 <dossier-du-skill>/scripts/tiktok.py --json <commande> ...
```

Les données locales (identifiants, jetons, historique, file d'attente) sont dans `~/.tiktok-manager/`.
Ne les affiche jamais et ne les recopie jamais dans la conversation.

## 1. Avant tout : vérifier l'installation

Lance `doctor`. Il dit ce qui manque, et l'étape suivante en découle :

| Problème signalé | Quoi faire |
|---|---|
| App non configurée | Guide l'utilisateur avec `references/setup.md` (création de l'app sur developers.tiktok.com), puis `setup --client-key … --client-secret …`. Demande-lui de lancer lui-même cette commande ou d'exporter `TIKTOK_CLIENT_KEY` / `TIKTOK_CLIENT_SECRET`, plutôt que de coller le secret dans le chat. |
| Pas de compte connecté | `auth login` (ouvre le navigateur et capte la redirection sur `127.0.0.1:8765`). Sans navigateur local (bac à sable, serveur) : `auth url`, l'utilisateur ouvre le lien, puis te renvoie l'URL de redirection pour `auth exchange "<url>"`. |
| Réseau injoignable | L'environnement bloque `open.tiktokapis.com` (cas fréquent du bac à sable cloud). Si tu as un shell ou un accès fichiers sur l'ordinateur de l'utilisateur, lance le script là-bas (ses jetons sont dans son `~/.tiktok-manager`). Sinon, dis-le clairement : il faut Claude Code / un poste local, ou autoriser le domaine dans les réglages réseau. |
| Scopes manquants | Le scope n'est pas activé dans l'app TikTok, ou l'utilisateur ne l'a pas coché. Corrige l'app, puis relance `auth login`. |

Le jeton d'accès dure 24 h ; le script le rafraîchit tout seul (le refresh token dure environ 1 an).

## 2. Statistiques et analyse

| Besoin | Commande |
|---|---|
| Profil, abonnés, likes totaux | `profile` |
| Dernières vidéos avec leurs stats | `videos list --limit 30` |
| Stats de vidéos précises | `videos get <id> <id>…` |
| Analyse complète | `stats summary --limit 50` |
| Enregistrer un point d'historique | `stats snapshot` |
| Croissance sur N jours | `stats growth --days 7` |
| Export CSV (Excel FR, séparateur `;`) | `stats export -o fichier.csv` |

`stats summary` renvoie les totaux, les moyennes et la médiane des vues, l'engagement
((likes+commentaires+partages)/vues), le rythme de publication, les meilleurs jours, heures et
durées, les hashtags qui performent, le top vues, le top engagement et les vidéos les plus faibles.
Ne recopie pas ce JSON tel quel : transforme-le en conseils concrets. Par exemple « tes vidéos de
15 à 30 s font 2× plus de vues, publie plutôt le jeudi vers 18 h, #astuce surperforme ». Précise sur
combien de vidéos porte l'analyse et ne conclus pas à partir de 3 posts. Pour un graphique ou un
tableau de bord, construis-le à partir du JSON.

L'API ne donne pas d'historique : la croissance n'existe que si des instantanés ont été pris.
Propose de programmer `stats snapshot` une fois par jour (tâche planifiée ou cron) dès que
l'utilisateur s'intéresse à son évolution.

Limites de l'API publique à annoncer franchement quand on te les demande : pas de démographie de
l'audience, pas de temps de visionnage ni de taux de complétion, pas de sources de trafic. Ces
données ne sont que dans TikTok Studio.

## 3. Publier

Une publication est publique et engage l'utilisateur. Les règles de TikTok exigent en plus que
l'utilisateur choisisse lui-même la confidentialité et les options d'interaction. D'où ce
déroulé :

1. `creator-info` : récupère les confidentialités autorisées, la durée max et les options
   bloquées par le compte.
2. Montre un récapitulatif à l'utilisateur : fichier, légende complète (avec les hashtags par
   défaut ajoutés), confidentialité, commentaires, duo, collage, contenu sponsorisé ou IA. Fais une
   simulation avec `--dry-run` si tu as un doute.
3. Publie seulement après son accord explicite sur ce récapitulatif.
4. Suis le résultat avec `--wait` ou `post status <publish_id> --wait`.

```bash
# Vidéo locale (envoyée en morceaux automatiquement, jusqu'à 4 Go)
tiktok.py --json post video clip.mp4 --title "Ma légende #fyp" --privacy public --wait
# Options : --disable-comment --disable-duet --disable-stitch --aigc --brand-content --brand-organic --cover-ms 1500
# Vidéo hébergée (domaine vérifié dans le portail TikTok obligatoire)
tiktok.py --json post video https://mondomaine.com/v.mp4 --privacy amis --title "…"
# Brouillon : arrive dans la boîte de réception TikTok, l'utilisateur finit dans l'app (son, effets)
tiktok.py --json post video clip.mp4 --draft
# Carrousel photo (1 à 35 URLs https sur un domaine vérifié)
tiktok.py --json post photos https://…/1.jpg https://…/2.jpg --title "Titre" --description "… #tag" --privacy public
```

Confidentialité : `PUBLIC_TO_EVERYONE`, `MUTUAL_FOLLOW_FRIENDS`, `FOLLOWER_OF_CREATOR`, `SELF_ONLY`
(alias : `public`, `amis`, `abonnes`, `prive`). Elle doit figurer dans les options de
`creator-info`.

`--fallback-draft` (aussi sur `queue add`) bascule automatiquement en brouillon si TikTok refuse la
publication directe parce que l'app n'est pas encore auditée : utile pour une automatisation qui ne
doit jamais échouer.

Le brouillon (`--draft`) est le bon choix quand l'utilisateur veut ajouter une musique tendance ou
des effets : l'API ne pose pas de son sur une vidéo directe.

### App non auditée (cas le plus fréquent au début)

Tant que l'app n'a pas passé l'audit de TikTok, les publications directes sont limitées à la
visibilité privée et le compte doit être en privé. Si tu vois
`unaudited_client_can_only_post_to_private_accounts` ou si tout sort en `SELF_ONLY`, explique-le :
c'est une règle de TikTok, pas un bug. Les solutions sont l'audit (voir `references/setup.md`) ou le
mode `--draft`.

## 4. Planifier des publications

TikTok ne propose pas de planification par API. Le skill tient donc une file d'attente locale :

```bash
tiktok.py --json queue add clip.mp4 --when "2026-12-24 18:00" --title "…" --privacy public
tiktok.py --json queue add clip2.mp4 --when "+2h" --draft
tiktok.py --json queue list            # --all pour l'historique
tiktok.py --json queue remove <id>
tiktok.py --json queue run             # publie ce qui est à échéance
```

La file d'attente ne publie rien toute seule : il faut lancer `queue run` régulièrement (cron
toutes les 15 min, ou une tâche planifiée Claude). Dis-le à l'utilisateur au moment où il planifie,
et propose de mettre en place ce déclencheur. Le récapitulatif et l'accord de l'utilisateur ont lieu
au moment du `queue add`, puisque c'est là qu'il choisit les réglages.

Sous Windows, le dépôt fournit `connecter-tiktok.bat` (double-clic) pour configurer l'app et connecter
le compte sans terminal ; une tâche planifiée Windows (`schtasks /SC MINUTE /MO 15`) remplace cron.

## 5. Réglages

`config show`, `config set <clé> <valeur>`, `config reset`. Clés disponibles : `privacy_level`,
`disable_comment`, `disable_duet`, `disable_stitch`, `is_aigc`, `brand_content_toggle`,
`brand_organic_toggle`, `hashtags` (ajoutés à chaque légende), `chunk_size_mb`.

L'API publique ne permet pas de modifier le profil TikTok lui-même (nom, bio, photo, compte
privé ou public, paramètres de confidentialité du compte). Si l'utilisateur le demande, dis-le
simplement et propose ce que le skill sait faire : les réglages de publication ci-dessus, ou une
bio rédigée qu'il collera lui-même dans l'app.

## 6. Erreurs

Le script traduit les erreurs de TikTok en français et propose une solution (`→ …`). Les plus
courantes :

- `rate_limit_exceeded` : 6 requêtes par minute et par jeton pour la publication. Attends avant de
  relancer.
- `spam_risk_too_many_posts` : quota quotidien du compte atteint. Reporte la publication au
  lendemain avec `queue`.
- `privacy_level_option_mismatch` : relis `creator-info`.
- `url_ownership_unverified` : le domaine de l'URL n'est pas vérifié. Envoie plutôt le fichier
  local.

Pour le détail des endpoints, des champs et des codes d'erreur : `references/api.md`.
