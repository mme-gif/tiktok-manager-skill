# Référence API TikTok utilisée par le skill

Base : `https://open.tiktokapis.com`. En-tête `Authorization: Bearer <access_token>`.
Les réponses suivent le format `{"data": {...}, "error": {"code": "ok", "message": "", "log_id": "..."}}`.

## OAuth (Login Kit v2, desktop)

| Étape | Détail |
|---|---|
| Autorisation | `GET https://www.tiktok.com/v2/auth/authorize/` avec `client_key`, `scope` (séparés par des virgules), `response_type=code`, `redirect_uri`, `state`, `code_challenge`, `code_challenge_method=S256` |
| PKCE | verifier de 43 à 128 caractères `[A-Za-z0-9-._~]`. **challenge = SHA256(verifier) en HEX** (particularité TikTok, pas en base64url) |
| Redirect desktop | `localhost` ou `127.0.0.1`, port obligatoire (le joker `*` est accepté), http autorisé, sans paramètres |
| Jeton | `POST /v2/oauth/token/` (form-urlencoded) : `client_key`, `client_secret`, `code`, `grant_type=authorization_code`, `redirect_uri`, `code_verifier` |
| Rafraîchissement | même endpoint, `grant_type=refresh_token`, `refresh_token`. L'access token dure 24 h, le refresh token environ 365 jours |
| Révocation | `POST /v2/oauth/revoke/` : `client_key`, `client_secret`, `token` |

## Display API

| Endpoint | Scope | Notes |
|---|---|---|
| `GET /v2/user/info/?fields=…` | basic / profile / stats | `follower_count`, `following_count`, `likes_count`, `video_count` exigent `user.info.stats`. `bio_description`, `username`, `is_verified`, `profile_deep_link` exigent `user.info.profile` |
| `POST /v2/video/list/?fields=…` | `video.list` | corps `{max_count ≤ 20, cursor}`, réponse `{videos, cursor, has_more}`. Vidéos publiques uniquement |
| `POST /v2/video/query/?fields=…` | `video.list` | corps `{filters: {video_ids: [≤ 20]}}` |

Champs vidéo : `id, title, video_description, create_time, duration, cover_image_url, share_url,
embed_link, view_count, like_count, comment_count, share_count`.

## Content Posting API

| Endpoint | Usage |
|---|---|
| `POST /v2/post/publish/creator_info/query/` | `privacy_level_options`, `comment_disabled`, `duet_disabled`, `stitch_disabled`, `max_video_post_duration_sec`, `creator_username`, `creator_nickname`. **À appeler avant chaque publication directe** |
| `POST /v2/post/publish/video/init/` | Direct Post vidéo : `{post_info, source_info}` |
| `POST /v2/post/publish/inbox/video/init/` | Brouillon (boîte de réception) : `{source_info}`, scope `video.upload` |
| `POST /v2/post/publish/content/init/` | Photos : `media_type=PHOTO`, `post_mode=DIRECT_POST\|MEDIA_UPLOAD`, `source_info.source=PULL_FROM_URL`, `photo_images`, `photo_cover_index` |
| `PUT <upload_url>` | envoi des morceaux : `Content-Range: bytes début-fin/total`, `Content-Type: video/mp4\|video/quicktime\|video/webm`. Réponse 206 (morceau suivant) puis 201 (terminé). L'URL est valable 1 h |
| `POST /v2/post/publish/status/fetch/` | `{publish_id}` → `status` : `PROCESSING_UPLOAD`, `PROCESSING_DOWNLOAD`, `SEND_TO_USER_INBOX`, `PUBLISH_COMPLETE`, `FAILED` (+ `fail_reason`, `publicaly_available_post_id`) |

`post_info` (vidéo) : `title` (2200 caractères max), `privacy_level`, `disable_duet`,
`disable_comment`, `disable_stitch`, `video_cover_timestamp_ms`, `brand_content_toggle`,
`brand_organic_toggle`, `is_aigc`.

`source_info` : `{source: FILE_UPLOAD, video_size, chunk_size, total_chunk_count}` ou
`{source: PULL_FROM_URL, video_url}`.

### Règles de découpage (FILE_UPLOAD)

- Un morceau fait entre 5 et 64 Mo. Le dernier peut aller jusqu'à 128 Mo et absorbe le reste.
- `total_chunk_count = floor(video_size / chunk_size)`, entre 1 et 1000. Les morceaux partent
  dans l'ordre.
- Sous 5 Mo (ou sous la taille d'un morceau), un seul envoi avec `chunk_size = video_size`.
- La vidéo pèse 4 Go au maximum.

### PULL_FROM_URL

L'URL doit être en https, sur un domaine ou un préfixe d'URL **vérifié** dans le portail
développeur. Les redirections ne sont pas suivies.

### Limites

- 6 requêtes par minute et par jeton sur les endpoints de publication (HTTP 429
  `rate_limit_exceeded`).
- Un quota quotidien de publications par compte (`spam_risk_too_many_posts`) et un quota
  d'utilisateurs actifs par app (`reached_active_user_cap`).
- App non auditée : publications en privé uniquement, compte privé obligatoire
  (`unaudited_client_can_only_post_to_private_accounts`).

## Ce que l'API publique ne permet pas

- Modifier le profil (nom, bio, avatar, confidentialité du compte).
- Lire ou modérer les commentaires, ou lire les messages privés (réservé à l'API Business ou
  Marketing).
- Démographie, temps de visionnage, taux de complétion, sources de trafic (TikTok Studio
  seulement).
- Planification côté TikTok (le skill la remplace par `queue` en local).
- Ajouter une musique du catalogue à une vidéo directe dans ce skill : passer par `--draft` puis
  finir dans l'app.
