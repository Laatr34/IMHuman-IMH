# IMHuman

Prototype de navigation « humaine » sur le fil Instagram d'un **compte réel**.
Défile `/`, aime ~20-30 % des posts, s'arrête seul. Aucun commentaire, aucune publication, aucun abonnement.

## Prérequis

- Linux avec Brave installé (`brave-browser`)
- Compte Instagram déjà connecté dans Brave
- Python 3

## Utilisation

```bash
./lancer.sh                             # scroll + likes (défaut), compte Brave déjà connecté
./lancer.sh --config                    # ouvre la fenêtre de configuration
./lancer.sh --only-scroll               # scroll seulement
./lancer.sh --only-likes                # like seulement
./lancer.sh --dry-run                   # test sans liker réellement
./lancer.sh --show-window               # affiche Brave
./lancer.sh --panel                     # petit tableau de bord Tkinter
./lancer.sh --help                      # affiche l'aide
```

Processus :
1. Connectez-vous à Instagram dans Brave (manuellement).
2. Fermez Brave complètement.
3. Lancez `./lancer.sh`.

Le programme réutilise la session Brave locale (profil `Default` par défaut). Si aucun compte connecté n'est trouvé, il vous demande de vous connecter dans Brave manuellement puis de relancer. Il n'ouvre pas de page de connexion lui-même.

Options utiles :
- `--dry-run` : simule les likes (aucun like réel), utile pour tester.
- `--max-likes N` : nombre max de likes pour la session.
- `--max-consecutive-likes N` : limite les likes d'affilée (défaut: 2) pour éviter un pattern suspect.
- `--only-scroll` : défile uniquement le fil.
- `--only-likes` : like les posts rencontrés (en respectant la limite de consécutifs).
- `--brave-profile-directory "Profile 1"` : autre profil Brave.

`Ctrl+C` : arrête l'application et ferme/kill Brave lancé par le programme.

Arrêts : 15-25 min, 15-20 likes, plafond quotidien (`PLAFOND_QUOTIDIEN` dans `main.py`, 40 par défaut),
vérification de sécurité Instagram (arrêt immédiat, validation manuelle requise), Ctrl+C.
Statistiques : `stats_instagram.json` (écrit en fin de session).

> Les sélecteurs `aria-label` n'ont pas été validés sur l'interface Instagram réelle (signalé dans le code).
