# IMHuman

Prototype de navigation « humaine » sur le fil Instagram d'un **compte réel** (profil Brave dédié `./instagram_profile`).
Défile `/`, aime ~20-30 % des posts, s'arrête seul. Aucun commentaire, aucune publication, aucun abonnement.

## Prérequis

- Linux avec Brave installé (`brave-browser`)
- Python 3

## Utilisation

```bash
./lancer.sh --connexion                 # ouvre Brave pour connecter le compte Instagram (profil dédié)
./lancer.sh --use-brave-profile         # utilise le compte déjà connecté dans Brave
./lancer.sh                             # lance la session (profil dédié)
./lancer.sh --dry-run                   # simule les likes
./lancer.sh --show-window               # affiche Brave
./lancer.sh --help                      # affiche l'aide
```

Deux modes :
- **Profil dédié (recommandé)** : `./lancer.sh --connexion` ouvre Brave, vous vous connectez à Instagram, puis Entrée dans le terminal. La session est conservée dans `./instagram_profile`.
- **Profil Brave existant** : `./lancer.sh --use-brave-profile` réutilise le profil Brave local où vous êtes déjà connecté à Instagram. **Brave doit être complètement fermé** avant le lancement (sinon le profil est verrouillé). Pour un autre profil Brave : `--brave-profile-directory "Profile 1"`.

Arrêts : 15-25 min, 15-20 likes, plafond quotidien (`PLAFOND_QUOTIDIEN` dans `main.py`, 40 par défaut),
vérification de sécurité Instagram (arrêt immédiat, validation manuelle requise), Ctrl+C.
Statistiques : `stats_instagram.json` (écrit en fin de session).

> Les sélecteurs `aria-label` n'ont pas été validés sur l'interface Instagram réelle (signalé dans le code).
