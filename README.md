# IMHuman

Prototype de navigation « humaine » sur le fil Instagram d'un **compte réel** (profil Brave dédié `./instagram_profile`).
Défile `/`, aime ~20-30 % des posts, s'arrête seul. Aucun commentaire, aucune publication, aucun abonnement.

## Prérequis

- Linux avec Brave installé (`brave-browser`)
- Python 3

## Utilisation

```bash
./lancer.sh --connexion     # ouvre Brave pour connecter le compte Instagram (1ère fois)
./lancer.sh                 # lance la session avec le compte connecté
./lancer.sh --dry-run       # simule les likes
./lancer.sh --show-window   # affiche Brave
./lancer.sh --panel         # petit tableau de bord Tkinter
./lancer.sh --help          # affiche l'aide
```

Premier lancement : `./lancer.sh --connexion` ouvre un onglet Brave ; connectez-vous au compte Instagram,
puis appuyez sur Entrée dans le terminal. La session est conservée dans `./instagram_profile`.

Arrêts : 15-25 min, 15-20 likes, plafond quotidien (`PLAFOND_QUOTIDIEN` dans `main.py`, 40 par défaut),
vérification de sécurité Instagram (arrêt immédiat, validation manuelle requise), Ctrl+C.
Statistiques : `stats_instagram.json` (écrit en fin de session).

> Les sélecteurs `aria-label` n'ont pas été validés sur l'interface Instagram réelle (signalé dans le code).
