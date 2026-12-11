# IMHuman

Prototype de navigation « humaine » sur le fil Instagram d'un **compte réel**.
Défile `/`, aime ~20-30 % des posts, s'arrête seul. Aucun commentaire, aucune publication, aucun abonnement.

## Prérequis

- Linux avec Brave installé (`brave-browser`)
- Compte Instagram déjà connecté dans Brave
- Python 3

## Utilisation

```bash
./lancer.sh                             # utilise le compte Instagram déjà connecté dans Brave
./lancer.sh --dry-run                   # simule les likes
./lancer.sh --show-window               # affiche Brave
./lancer.sh --panel                     # petit tableau de bord Tkinter
./lancer.sh --help                      # affiche l'aide
```

Processus :
1. Connectez-vous à Instagram dans Brave (manuellement).
2. Fermez Brave complètement.
3. Lancez `./lancer.sh`.

Le programme réutilise la session Brave locale (profil `Default` par défaut). Si aucun compte connecté n'est trouvé, il vous demande de vous connecter dans Brave manuellement puis de relancer. Il n'ouvre pas de page de connexion lui-même.

Option : `--brave-profile-directory "Profile 1"` pour un autre profil Brave.

Arrêts : 15-25 min, 15-20 likes, plafond quotidien (`PLAFOND_QUOTIDIEN` dans `main.py`, 40 par défaut),
vérification de sécurité Instagram (arrêt immédiat, validation manuelle requise), Ctrl+C.
Statistiques : `stats_instagram.json` (écrit en fin de session).

> Les sélecteurs `aria-label` n'ont pas été validés sur l'interface Instagram réelle (signalé dans le code).
