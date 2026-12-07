# Mémoriser : l'extension Safari

Un clic sur l'icône « Mémoriser » de la barre d'outils de Safari envoie la page
ouverte à la box coeos-brain, comme une page web déposée. Un petit panneau affiche
le résultat (« Page mémorisée », « Déjà dans la mémoire »…) et se ferme seul.

La page part telle que Safari l'affiche, HTML compris : une page derrière une
connexion ou un abonnement est donc lue comme vous la voyez. Si Safari ne laisse
pas lire la page (PDF, page système), seule l'adresse part et la box télécharge
la page elle-même. Une vidéo YouTube est lue par ses sous-titres.

## Comment ça marche

- `../extension/` : l'extension web, commune à Safari et Chrome (manifeste,
  `popup.html`, `popup.js`, `config.js`). Le popup lit l'adresse, le titre et le
  HTML de l'onglet ; dans Safari, il les passe à la partie native de l'extension.
- `Shared (Extension)/BoxClient.swift` : la partie native. Elle lit le jeton du
  bouton dans l'administration de la box (`GET :8080/api/pin`), puis poste la page
  sur `POST /clip`, la même porte que le favori « Mémoriser ». Une requête native
  ne porte pas d'en-tête `Origin` : la box la voit comme une requête locale, sans
  réglage particulier.
- `Shared (App)/` : la fenêtre de l'app, qui dit si l'extension est activée et si
  la box `memory.local` répond.

L'adresse de la box est un réglage du panneau (bouton « Réglages »), par défaut
`http://memory.local`, l'adresse standard d'une box. Une box qui porte un autre
nom se règle une fois dans le panneau. Toujours un nom en `.local`, jamais une
adresse IP.

## Installation sur le Mac

Le plus simple : administration de la box, onglet Raccourcis, « Télécharger pour
Safari ». La box sert l'app notariée de `dist/Coeos-Memoriser.zip`, celle de sa
version. Pour la construire soi-même, il faut Xcode :

1. Dans le Terminal :

   ```bash
   ~/Claude/code/coeos-brain/safari/build.sh
   ```

   Le script construit l'app, la signe avec le certificat Developer ID, la fait
   notariser par Apple (clé App Store Connect de `~/.appstoreconnect`, quelques
   minutes), l'installe dans `/Applications/Coeos Memoriser.app` et l'ouvre. Il
   finit par `OK -> … v1.0 (build N), notariee`.

   La notarisation est indispensable : Safari n'affiche une extension installée
   hors App Store que si son app est signée Developer ID **et** notariée. Sans
   elle, l'extension n'apparaît pas dans les réglages.
2. Si macOS demande l'accès au réseau local pour « Coeos Memoriser » : Autoriser.
   La fenêtre de l'app doit afficher « Box joignable : memory.local » (pour une
   box d'un autre nom, ce message ne compte pas : régler son adresse dans le
   panneau au premier clic).
3. Safari › Réglages › Extensions : cocher « Mémoriser ». Si elle n'y est pas,
   quitter Safari et le rouvrir.
4. Dans Réglages › Extensions › Mémoriser, autoriser l'extension sur tous les
   sites web. Sans cela, Safari demande l'accès au premier clic sur chaque site ;
   refusé, seule l'adresse part.
5. Si l'icône n'est pas dans la barre d'outils : Présentation › Personnaliser la
   barre d'outils, y glisser « Mémoriser ».

Vérification : ouvrir un article, cliquer sur l'icône. Le panneau affiche « Page
mémorisée » ; l'article est trouvable dans la mémoire quelques minutes plus tard.

Sans notarisation (`build.sh --no-notarize`, ou un Mac sans le certificat), il
faut activer Safari › Réglages › Avancées › « Afficher les fonctionnalités pour
les développeurs web », puis Développement › « Autoriser les extensions non
signées », à refaire à chaque lancement de Safari.

Mise à jour : relancer `build.sh`, puis committer `dist/Coeos-Memoriser.zip`
pour que la prochaine version de la box distribue cette app. Le numéro de build augmente à chaque fois ;
la version (fichier `VERSION`) change à chaque évolution. Le numéro s'affiche dans
la fenêtre de l'app et au bas du panneau après un envoi.

## iPhone et iPad

Le projet contient aussi l'app iOS. Elle compile, mais n'a pas encore été essayée
sur un appareil.

1. Ouvrir `Coeos Memoriser.xcodeproj` dans Xcode, choisir le schéma
   « Coeos Memoriser (iOS) » et l'iPhone branché, puis Run (équipe U2YXX868N2).
2. À l'ouverture de l'app, autoriser l'accès au réseau local.
3. Réglages › Apps › Safari › Extensions › Mémoriser : activer, et autoriser sur
   tous les sites web.
4. Dans Safari, l'extension est dans le menu de la barre d'adresse.

## En cas de problème

- « La box ne répond pas » : la box est éteinte, hors du réseau, ou l'adresse du
  réglage est fausse. Ouvrir l'app : elle dit si `memory.local` répond.
- « L'administration de la box … n'a pas donné le jeton » : la box n'est pas en
  mode ouvert, ou son administration (port 8080) est arrêtée.
- « Bouton non reconnu » : le jeton a été régénéré entre deux requêtes ;
  recommencer.
