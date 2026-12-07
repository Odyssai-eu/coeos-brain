# Mémoriser : l'extension du navigateur

Un clic sur l'icône « Mémoriser » envoie la page ouverte à la box coeos-brain,
telle que le navigateur l'affiche (HTML compris, donc derrière une connexion
aussi). Le panneau affiche le résultat et se ferme seul.

Ce dossier est l'extension web, commune aux deux navigateurs :

- **Chrome** (et ses dérivés) : chargé tel quel. Le popup lit le jeton du bouton
  sur `:8080/api/pin`, puis poste la page sur `/clip`. La box accepte l'origine
  `chrome-extension://` (`gateway/hostcheck.py`).
- **Safari** : empaqueté dans l'app `../safari/` ; l'envoi passe par la partie
  native de l'extension (voir `../safari/README.md`).

`config.js` porte l'adresse par défaut, `http://nautilus.local`. La box réécrit
cette ligne dans le zip qu'elle sert : l'extension téléchargée depuis une box
vise cette box. L'adresse se change dans le panneau, bouton « Réglages ».

## Installer dans Chrome

1. Administration de la box, onglet Raccourcis, « Télécharger pour Chrome ».
2. Décompresser, ranger le dossier « Memoriser-Chrome » à un endroit où il
   restera : Chrome le relit à chaque démarrage.
3. Ouvrir `chrome://extensions`, activer « Mode développeur » (en haut à droite).
4. « Charger l'extension non empaquetée », choisir le dossier.
5. Épingler l'icône : bouton des extensions (pièce de puzzle), épingle à côté
   de « Mémoriser ».

Mise à jour : télécharger de nouveau, remplacer le dossier, puis la flèche de
rechargement de l'extension dans `chrome://extensions`.
