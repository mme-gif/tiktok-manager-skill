# 🎬 tiktok-manager — un skill Claude pour piloter son compte TikTok

Connectez votre compte TikTok à Claude et gérez-le en langage naturel :

> « Publie `montage_final.mp4` ce soir à 18 h avec la légende "3 astuces que personne ne connaît #astuce" en public »
> « Comment ont marché mes 30 dernières vidéos ? À quelle heure je devrais poster ? »
> « Combien d'abonnés j'ai gagné cette semaine ? »

Le skill passe uniquement par l'**API officielle TikTok for Developers**, avec votre propre app. Il
n'y a ni scraping ni navigateur automatisé, et donc aucun risque de bannissement lié à l'outil.

## ✨ Fonctions

| | |
|---|---|
| 🔐 **Connexion** | OAuth 2.0 + PKCE, jeton rafraîchi automatiquement, révocation en une commande |
| 📤 **Publication** | Vidéo locale (envoi en morceaux jusqu'à 4 Go), vidéo par URL, carrousel photo, brouillon dans la boîte de réception TikTok |
| 🗓️ **Planification** | File d'attente locale (`queue add --when "2026-12-24 18:00"`) exécutée par cron ou par une tâche planifiée |
| 📊 **Statistiques** | Profil, abonnés, vues, likes, commentaires, partages, taux d'engagement par vidéo |
| 🧠 **Analyse** | Meilleurs jours, heures et durées, hashtags qui performent, top et flop, rythme de publication |
| 📈 **Croissance** | Instantanés quotidiens et évolution des abonnés et des vues sur N jours |
| 📁 **Export** | CSV prêt pour Excel (séparateur `;`, UTF-8 BOM) |
| ⚙️ **Réglages** | Confidentialité, commentaires, duo et collage par défaut, hashtags ajoutés automatiquement, mention IA ou sponsorisée |
| 🩺 **Diagnostic** | `doctor` vérifie la config, le réseau, les scopes et les droits de publication |

Aucune dépendance : il suffit de **Python 3.8+**. `ffprobe` est optionnel (contrôle de la durée
des vidéos).

## 🚀 Installation

### 1. Installer le skill

**Claude.ai / application Claude** : téléchargez `tiktok-manager.skill` depuis les
[Releases](../../releases) et importez-le dans *Paramètres → Capacités → Skills* (si votre
organisation l'autorise).

**Claude Code** :

```bash
git clone https://github.com/mme-gif/tiktok-manager-skill.git
cp -r tiktok-manager-skill/tiktok-manager ~/.claude/skills/
```

> Pour l'envoi de vidéos et la connexion par navigateur, Claude Code ou une exécution locale est
> l'idéal. Dans un bac à sable cloud, le domaine `open.tiktokapis.com` doit être autorisé.

### 2. Créer votre app TikTok (environ 15 min)

Le pas-à-pas est dans [`tiktok-manager/references/setup.md`](tiktok-manager/references/setup.md).
En bref :

1. Sur [developers.tiktok.com](https://developers.tiktok.com), créer une app.
2. Ajouter **Login Kit** (Desktop, redirect `http://127.0.0.1:8765/callback/`), **Display API** et
   **Content Posting API** (Direct Post).
3. Activer les scopes `user.info.basic, user.info.profile, user.info.stats, video.list,
   video.upload, video.publish`.

### 3. Connecter le compte

```bash
python3 tiktok-manager/scripts/tiktok.py setup --client-key XXX --client-secret YYY
python3 tiktok-manager/scripts/tiktok.py auth login
python3 tiktok-manager/scripts/tiktok.py doctor
```

Vous pouvez aussi simplement demander à Claude : *« connecte mon compte TikTok »*. Il vous guidera.

## 🧰 Commandes

```text
setup        --client-key --client-secret [--redirect-uri] [--scopes]
auth         login | url | exchange <url> | refresh | status | logout
profile
videos       list [--limit N] | get <id…>
stats        summary [--limit N] | snapshot | growth [--days N] | export [-o fichier.csv]
creator-info
post video   <fichier|url> --title … --privacy public|amis|abonnes|prive
             [--disable-comment] [--disable-duet] [--disable-stitch] [--aigc]
             [--brand-content] [--brand-organic] [--cover-ms N] [--draft] [--dry-run] [--wait]
post photos  <url…> --title … --description … --privacy … [--cover-index N] [--auto-music]
post status  <publish_id> [--wait]
queue        add <fichier> --when "AAAA-MM-JJ HH:MM"|+2h … | list [--all] | remove <id> | run
config       show | set <clé> <valeur> | reset
doctor
```

Ajoutez `--json` avant la commande pour une sortie lisible par une machine (c'est ce que Claude
utilise).

## ⚠️ Limites (celles de TikTok, pas du skill)

- **App non auditée** : les publications directes sont privées et le compte doit être privé. Il
  faut demander l'audit Content Posting API, ou utiliser `--draft` en attendant.
- Pas de modification du profil (bio, nom, avatar) via l'API publique.
- Pas de commentaires ni de messages privés, pas de démographie ni de temps de visionnage.
- 6 requêtes par minute pour la publication, avec un quota quotidien de posts par compte.
- La planification est locale : il faut lancer `queue run` périodiquement (cron ou tâche
  planifiée).

## 🧪 Tests

Une suite de 37 tests de bout en bout tourne contre un faux serveur d'API (aucun appel réel à
TikTok) :

```bash
bash tests/run_tests.sh
```

## 🔒 Confidentialité

Tout reste sur votre machine, dans `~/.tiktok-manager/` (permissions `700` et `600`). Le skill
n'envoie rien ailleurs qu'à l'API de TikTok.

## 📄 Licence

MIT. Projet indépendant, **non affilié à TikTok ni à ByteDance**. TikTok est une marque de ses
propriétaires respectifs. L'utilisation de l'API est soumise aux
[conditions de TikTok for Developers](https://www.tiktok.com/legal/page/global/tik-tok-developer-terms-of-service/en).
