# Créer l'app TikTok et connecter le compte

Il faut compter une quinzaine de minutes. L'app est personnelle : chaque personne qui utilise le
skill crée la sienne, ce qui garde ses identifiants et son quota à elle.

## 1. Compte développeur

1. Aller sur https://developers.tiktok.com et se connecter avec son compte TikTok.
2. **Manage apps → Connect an app** et choisir le type *Individual* (ou une organisation).
3. Renseigner le nom, l'icône, la catégorie, une description, ainsi que les URLs des conditions
   d'utilisation et de la politique de confidentialité. Une page GitHub Pages ou un simple Gist
   public suffit pour un usage personnel.

## 2. Produits à ajouter (onglet *Products*)

| Produit | Pourquoi |
|---|---|
| **Login Kit** | Connexion OAuth. Plateforme : **Desktop**. Redirect URI : `http://127.0.0.1:8765/callback/` (doit être identique, au caractère près, à celle donnée à `setup`) |
| **Display API** | Profil, liste des vidéos et statistiques |
| **Content Posting API** | Publication. Activer **Direct Post** pour publier sans passer par la boîte de réception |

## 3. Scopes (onglet *Scopes*)

Cocher : `user.info.basic`, `user.info.profile`, `user.info.stats`, `video.list`,
`video.upload`, `video.publish`.

Pour n'utiliser qu'une partie des fonctions, on peut réduire la liste, par exemple :
`setup --scopes user.info.basic,user.info.stats,video.list` pour les statistiques seules.

## 4. Mode Sandbox ou Production

- **Sandbox** : immédiat, sans validation. Ajouter son propre compte TikTok comme *Target user*.
  C'est parfait pour tester.
- **Production** : soumettre l'app à la revue (onglet *App review*), en expliquant l'usage
  (« outil personnel de gestion de mon compte via un assistant IA ») et en joignant une courte
  vidéo de démonstration.

### Audit de la Content Posting API

Sans audit, les publications directes restent **privées** (visibles par l'auteur seul) et le
compte doit être en privé pendant la publication. Pour publier en public :

1. Faire valider l'app en production.
2. Demander l'audit Direct Post depuis la page Content Posting API.
3. Respecter les consignes d'interface de TikTok : l'utilisateur choisit lui-même la
   confidentialité et les options, voit un aperçu et consent explicitement. Le skill suit déjà ce
   déroulé, puisque Claude montre un récapitulatif et attend l'accord avant de publier.

En attendant l'audit, `post video … --draft` fonctionne pleinement : la vidéo arrive dans la boîte
de réception TikTok et on la publie depuis l'app.

## 5. Brancher le skill

```bash
python3 scripts/tiktok.py setup --client-key VOTRE_CLIENT_KEY --client-secret VOTRE_CLIENT_SECRET
python3 scripts/tiktok.py auth login      # ouvre le navigateur, autoriser, c'est fini
python3 scripts/tiktok.py doctor          # tout doit être ✔
```

Les variables d'environnement `TIKTOK_CLIENT_KEY` et `TIKTOK_CLIENT_SECRET` remplacent la config
enregistrée (pratique en CI). `TIKTOK_MANAGER_HOME` change le dossier des données.

**Sans navigateur sur la machine** (serveur, bac à sable) :

```bash
python3 scripts/tiktok.py auth url               # copier le lien, l'ouvrir sur n'importe quel appareil
# après l'autorisation, la page 127.0.0.1 ne s'affichera pas : c'est normal, copier son URL complète
python3 scripts/tiktok.py auth exchange "http://127.0.0.1:8765/callback/?code=…&state=…"
```

## 6. Automatiser (optionnel)

```cron
*/15 * * * *  python3 /chemin/tiktok-manager/scripts/tiktok.py queue run    >> ~/.tiktok-manager/queue.log 2>&1
0 9 * * *     python3 /chemin/tiktok-manager/scripts/tiktok.py stats snapshot >> ~/.tiktok-manager/stats.log 2>&1
```

## Sécurité

- `~/.tiktok-manager/` est créé en `700` et les fichiers sensibles en `600`.
- Ne jamais committer `config.json` ni `tokens.json` (déjà dans le `.gitignore` du dépôt).
- `auth logout` révoque l'accès côté TikTok et supprime les jetons locaux.
- On peut aussi retirer l'accès depuis l'app TikTok : *Paramètres → Sécurité → Apps autorisées*.
