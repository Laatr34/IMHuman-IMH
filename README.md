# IMHuman

Prototype de navigation « humaine » sur le fil Instagram d'un **compte réel**.
Défile `/`, aime ~20-30 % des posts, s'arrête seul. Aucun commentaire, aucune publication, aucun abonnement.

## Prérequis

- Linux avec Brave installé (`brave-browser`)
- Compte Instagram déjà connecté dans Brave
- Python 3

## Utilisation

```bash
./lancer.sh --config                    # fenêtre de configuration (likes/scrolls/limites)
./lancer.sh                             # scroll + likes (défaut)
./lancer.sh --only-scroll               # scroll seulement
./lancer.sh --only-likes                # like seulement
./lancer.sh --dry-run                   # test sans liker réellement
./lancer.sh --show-window               # affiche la session Brave ouverte par l'app
./lancer.sh --panel                     # petit tableau de bord Tkinter
./lancer.sh --help                      # affiche l'aide
```

Processus :
1. Connectez-vous à Instagram dans Brave (manuellement).
2. Lancez `./lancer.sh`.

L'application ouvre **sa propre session Brave** (profil séparé, pas en navigation privée) en réutilisant la connexion Instagram du profil Brave local ; vous n'avez pas besoin de fermer votre Brave existant. À l'arrêt, elle ferme uniquement la session Brave qu'elle a ouverte.

Options utiles :
- `--config` : règle max likes/scrolls session, durée, likes consécutifs, limite likes/jour et limite scrolls/jour (`undefined` = infini).
- `--dry-run` : simule les likes (aucun like réel).
- `--max-likes N` / `--max-scrolls N` : limites de session.
- `--max-consecutive-likes N` : limite les likes d'affilée (défaut: 2).
- `--only-scroll` / `--only-likes`.
- `--brave-profile-directory "Profile 1"` : autre profil Brave source.

`Ctrl+C` : arrête l'application et ferme la session Brave ouverte par l'application.

Arrêts : 15-25 min, 15-20 likes, plafond quotidien (`PLAFOND_QUOTIDIEN` dans `main.py`, 40 par défaut),
vérification de sécurité Instagram (arrêt immédiat, validation manuelle requise), Ctrl+C.
Statistiques : `stats_instagram.json` (écrit en fin de session).

> Les sélecteurs `aria-label` n'ont pas été validés sur l'interface Instagram réelle (signalé dans le code).
