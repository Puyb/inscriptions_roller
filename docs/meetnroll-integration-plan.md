# Intégration Meet and Roll : créer la bourse depuis l'admin d'une édition

Statut : **validé le 20/12/2026** (propositions du §8 retenues), implémenté sur la branche `feature/meetnroll-course`. Périmètre : la création et la mise à jour d'une course
Meet and Roll depuis enduroller, puis l'accès au site Meet and Roll. Cela correspond aux
fiches meetnroll [7.1](../../meetnroll/docs/taches/7.1-liens-signes-api.md) (partie client
seulement) et [7.2](../../meetnroll/docs/taches/7.2-creation-course-enduroller.md), côté
enduroller.

Les autres usages de l'intégration sont hors périmètre : liens signés, préremplissage après
inscription (7.3), liens « pas d'équipe » (7.4), transfert d'équipier (7.5), webhook des places
(7.6) et préalable 7.0.

## 1. Ce qui existe déjà côté Meet and Roll

Le côté Meet and Roll est livré (commit `71ee1c6`, app `integration/`). **Aucune modification
n'y est nécessaire**, sauf les deux petites propositions du §7.

- `PUT /api/v1/integration/courses/{enduroller_key}` : création ou mise à jour idempotente
  (`integration/api.py`, `integration/courses.py`).
- `GET /api/v1/integration/ping` : vérifie la configuration et la clé.
- Authentification : `Authorization: Bearer <INTEGRATION_API_KEY>`. Pas de session ni de CSRF.
  Limite de 120 appels par minute.
- L'intégration n'est active que si `ENDUROLLER_URL`, `INTEGRATION_SECRET` et
  `INTEGRATION_API_KEY` sont définis côté Meet and Roll. Sinon, toutes les routes répondent 404.
- Réponses :

| Code | Cas | Corps |
|---|---|---|
| 201 | course créée | `{"url", "statut": "invitation_envoyee" \| "proprietaire_existant", "categories_orphelines": []}` |
| 200 | course mise à jour | `{"url", "statut": "mise_a_jour", "categories_orphelines": [...]}` |
| 400 | validation métier (`full_clean`) | `{"erreur": "validation", "detail": {"<champ>" ou "categories.<code>.<champ>": ["…"]}}` |
| 401 | clé absente ou invalide | `{"erreur": "cle_absente" \| "cle_invalide", "detail": "…"}` |
| 404 | intégration non configurée côté Meet and Roll | — |
| 422 | corps JSON non conforme au schéma (type, champ manquant) | `{"detail": [{"loc", "msg", "type"}]}` |
| 429 | limite de débit atteinte | `{"erreur": "limite_atteinte", …}` |

- Comportement déjà codé, qu'enduroller n'a pas à reproduire :
  - `uid` dérivé de la clé (`6hdp/2026` donne `6hdp-2026`, avec un suffixe en cas de
    collision) et jamais modifié ensuite ;
  - `lien_organisation="officiel"` et `publiee=False` ;
  - `active` à la création vaut `enduroller_active`. À une mise à jour, la course est activée si
    elle était inactive, sauf si l'admin de Meet and Roll l'a désactivée. Une mise à jour ne
    désactive jamais une course ;
  - catégories rapprochées par `code` : ajout et mise à jour. Une catégorie absente du message
    est **supprimée** si aucune annonce ne l'utilise, sinon elle est renvoyée dans
    `categories_orphelines`. Les champs propres à Meet and Roll (`epreuve`, `max_age`, `patins`)
    ne sont jamais écrasés ;
  - propriétaire : si un compte Meet and Roll existe avec `email_invitation`, il devient
    propriétaire. Sinon, une invitation valable 30 jours est envoyée, et la course est attribuée
    à la vérification de l'adresse ;
  - le logo est téléchargé depuis `logo_url` (http ou https, image de 5 Mo au plus). Un échec
    ne bloque pas la synchronisation. Le logo n'est retéléchargé à une mise à jour que si la
    course n'en a pas.

## 2. Parcours de l'organisateur

1. Sur le tableau de bord de `/course/`, section « Réglage de la course », l'organisateur voit
   le bouton **« Ouvrir une bourse aux équipiers (Meet and Roll) »**.
2. Le bouton mène à une **étape de sélection des catégories** (`/course/meetnroll/`) : la
   liste des catégories de l'édition, cochées par défaut à la création, avec le choix
   précédent pré-coché pour une mise à jour (mémorisé dans `Categorie.meetnroll`). Au moins
   une catégorie doit être cochée.
3. À la validation (POST), enduroller envoie l'édition et les catégories choisies à Meet and
   Roll, puis revient sur le tableau de bord avec un message (sur l'étape de sélection en cas
   d'erreur) :
   - création, compte existant : « Bourse créée sur Meet and Roll. Vous en êtes propriétaire :
     [Gérer la bourse] » ;
   - création, sans compte : « Bourse créée. Un e-mail d'invitation a été envoyé à
     `<email>` : créez votre compte Meet and Roll avec cette adresse pour en prendre
     possession. » ;
   - si la course enduroller n'est pas encore activée : ajout de « Elle sera visible après
     validation par l'administrateur de Meet and Roll. » ;
   - dans tous les cas : « Pensez à la publier depuis Meet and Roll, et à compléter l'âge
     maximum, les patins et l'épreuve des catégories si nécessaire. »
4. Le bouton devient alors **« Mettre à jour la bourse Meet and Roll »**, et un lien
   **« Voir sur Meet and Roll ↗ »** apparaît (nouvel onglet), qui pointe vers l'espace de
   gestion de la course (voir §5.4).
5. Un nouveau passage par l'étape de sélection renvoie les données à jour ; une catégorie
   décochée est retirée de la bourse. Les catégories orphelines sont signalées par
   un avertissement : « Catégories conservées sur Meet and Roll car utilisées par des
   annonces : X, Y. »

Il n'y a pas de synchronisation automatique à l'enregistrement de l'édition ou des catégories :
c'est l'organisateur qui décide quand pousser les changements (voir Q3).

## 3. Configuration (enduroller)

Les quatre variables de la fiche 7.1 sont lues dans `settings/docker.py` et valent `''`
(ou `[]`) par défaut dans `settings/default.py`.

| Variable | Rôle |
|---|---|
| `MEETNROLL_URL` | URL publique de Meet and Roll, par exemple `https://meet.enduroller.fr` |
| `INTEGRATION_API_KEY` | Clé envoyée en Bearer. Même valeur que côté Meet and Roll |
| `INTEGRATION_SECRET` | Secret des liens signés. **Non utilisé par cette tâche** (voir Q1) |
| `INTEGRATION_SECRET_ANCIENS` | Idem, pour la rotation |

Une fonction `meetnroll.integration_active()` renvoie vrai si `MEETNROLL_URL` et
`INTEGRATION_API_KEY` sont définis. Sinon, le bouton n'apparaît pas et la vue répond 404.

En développement, avec les deux `docker-compose` sur la même machine,
`MEETNROLL_URL=http://host.docker.internal:8000` ou un réseau Docker commun. Le logo, lui,
est téléchargé par Meet and Roll depuis l'URL publique d'enduroller (`Site`) : en local, il
échouera silencieusement, ce qui est sans conséquence.

## 4. Modèle de données

Migration : un seul champ, `Edition.meetnroll_uid`, de type `CharField(max_length=100,
blank=True, editable=False)`.

- On stocke l'**uid** plutôt que l'URL : les deux URL utiles, publique (`/courses/<uid>`) et de
  gestion (`/mes-courses/<uid>`), s'en déduisent, et un changement de domaine de Meet and Roll
  ne laisse pas d'URL périmées en base. L'uid est extrait de l'`url` de la réponse, dernier
  segment du chemin (voir Q4).
- Le champ n'est pas ajouté à `EditionForm.REPRISE` : il n'est donc pas copié à la création
  d'une nouvelle édition, puisque chaque édition est une course Meet and Roll distincte.
- Il n'est pas éditable dans l'admin. Seul un superuser peut le vider, via `/admin/`, s'il faut
  « délier » une édition.

La clé d'idempotence reste `edition.key` : même si `meetnroll_uid` est perdu, un nouveau clic
retrouve la course côté Meet and Roll sans la dupliquer.

## 5. Implémentation enduroller

### 5.1 Client : `inscriptions/meetnroll.py`

```python
class ErreurMeetnroll(Exception):
    """Message lisible pour l'organisateur ; `details` : erreurs par champ s'il y en a."""

def integration_active() -> bool
def appeler(methode, chemin, json=None) -> (statut, corps)   # requests, timeout (voir Q5)
def message_course(edition, user) -> dict                     # §5.2, pur, testable
def valider_message(message) -> list[str]                     # §5.3, avant tout appel
def synchroniser_course(edition, user) -> dict                # valide, appelle, enregistre meetnroll_uid
def url_gestion(edition) / url_publique(edition) -> str | None
```

- `appeler` envoie `Authorization: Bearer …`, `Accept: application/json` et un `User-Agent`
  générique (`enduroller`).
- Les erreurs réseau (`requests.RequestException`), les réponses non JSON et les codes 401,
  404, 422, 429 et 5xx sont convertis en `ErreurMeetnroll` avec un message adapté :
  « Meet and Roll injoignable », « clé d'intégration refusée, contactez l'administrateur »,
  « réessayez dans une minute »…
- Le 400 `validation` est converti en liste « champ : message », en traduisant les noms de
  champs Meet and Roll en libellés enduroller (`date_fermeture_inscriptions` devient « Date de
  fermeture des inscriptions », `categories.<code>.min_equipiers` devient « Catégorie <code> :
  nombre minimum d'équipiers »).
- Les appels sont journalisés au niveau INFO (clé, statut, durée), sans le corps.

### 5.2 Construction du message (`message_course`)

| Champ envoyé | Source enduroller | Remarque |
|---|---|---|
| clé (dans l'URL) | `edition.key` | Encodée avec `quote(key, safe='/')` |
| `nom` | `edition.nom` | |
| `organisateur` | `course.organisateur` | |
| `ville` | `course.ville` | |
| `pays` | `course.ville2.pays` si `ville2`, sinon `''` | Texte libre, converti en code ISO par Meet and Roll (`FR` par défaut) |
| `url` | `course.url` | Obligatoire des deux côtés |
| `url_inscription` | `edition.lien_externe` s'il existe, sinon `https://<Site>` + `reverse('inscriptions_create', kwargs={'course_uid': edition.key})` | |
| `logo_url` | `edition.logo` sinon `course.logo`, en URL absolue `https://<Site><MEDIA_URL>…` | `''` s'il n'y a pas de logo |
| `description` | `course.description or ''` | Texte brut des deux côtés |
| `date_course` | `edition.date` | ISO 8601 |
| `date_fermeture_inscriptions` | `edition.date_fermeture` | Même sémantique des deux côtés |
| `date_age` | `edition.date_age` ou `null` | |
| `enduroller_active` | `course.active` | La Course, pas l'Edition |
| `email_invitation` | `request.user.email` | Voir Q2 |
| `categories` | `edition.categories.filter(meetnroll=True).order_by('id')` (étape de sélection) | Voir ci-dessous |

Pour chaque catégorie : `code`, `nom`, `description or ''`, `min_equipiers`, `max_equipiers`,
`min_age` et `sexe`, avec les mêmes choix `H`, `F`, `HX`, `FX`, `X` et `''` des deux côtés.

Ne sont jamais envoyés : `validation` (JavaScript), les prix, les dossards, les transpondeurs et
la couleur de dossard.

### 5.3 Contrôles préalables (`valider_message`)

Les contraintes de Meet and Roll sont plus strictes que celles d'enduroller sur quelques points.
Pour éviter un aller-retour et donner un message précis, on les vérifie avant l'appel :

| Contrainte Meet and Roll | Risque côté enduroller | Message |
|---|---|---|
| `Categorie.code` ≤ 50 caractères | 200 autorisés | « Code de catégorie trop long pour Meet and Roll (50 max) : … » |
| `min_equipiers` ≥ 1 et ≤ `max_equipiers` | `IntegerField` sans borne | « Catégorie … : nombre d'équipiers incohérent » |
| `date_fermeture` ≤ `date` | non contrôlé | « La fermeture des inscriptions doit précéder la course » |
| `email_invitation` non vide | `User.email` facultatif | « Renseignez une adresse e-mail sur votre compte enduroller » |
| codes uniques dans l'édition | non contrôlé | « Code de catégorie en double : … » |

Si un contrôle échoue, rien n'est envoyé et les messages s'affichent dans l'admin.

### 5.4 Vue et bouton (admin `/course/`)

- La route `re_path(r'^meetnroll/$', self.admin_view(self.meetnroll),
  name='course_meetnroll')` est ajoutée dans `CourseAdminSite.get_urls()`.
- La vue :
  - en **GET**, affiche l'étape de sélection des catégories (`admin/meetnroll_categories.html`,
    ajoutée le 2026-12-21) : cases pré-cochées d'après `Categorie.meetnroll` (booléen, vrai
    par défaut, non éditable dans le formulaire des catégories, recopié avec les catégories
    lors de la création d'une édition depuis une précédente) ;
  - en **POST** (CSRF de l'admin), lit `categories` (identifiants, ceux d'une autre édition
    sont ignorés), refuse une sélection vide, enregistre `Categorie.meetnroll` puis
    synchronise ;
  - travaille sur l'édition du cookie (`getCourse(request)`), comme les autres vues de
    `CourseAdminSite` ;
  - est réservée à `request.user.is_superuser or est_organisateur(request.user, edition.key)`.
    Sinon, `PermissionDenied`. Elle répond 404 si l'intégration est inactive ;
  - appelle `synchroniser_course`, ajoute les messages (`messages.success`, `warning`
    ou `error`) et redirige vers le tableau de bord (`course:index`), ou vers l'étape de
    sélection en cas d'erreur.
- Le bouton se place dans le tableau de bord (`admin/dashboard.html`, section « Réglage de
  la course », contexte ajouté par `CourseAdminSite.index`), si l'intégration est active
  (il était d'abord dans les outils de `edition/change_form.html`, déplacé le 2026-12-20) :
  - une tuile « Ouvrir une bourse… » ou « Mettre à jour… », lien vers l'étape de sélection ;
  - si `meetnroll_uid` est renseigné, un lien `target="_blank" rel="noopener"` « Voir sur Meet
    and Roll ↗ » vers **`MEETNROLL_URL/mes-courses/<uid>`**. La page publique
    `/courses/<uid>` répond 404 tant que la course n'est pas activée **et** publiée ; le lien de
    gestion, lui, fonctionne dès que l'organisateur est connecté comme propriétaire (sinon,
    Meet and Roll lui demande de se connecter par code e-mail).
- Le contexte du gabarit reçoit `meetnroll_bouton`, `meetnroll_uid` et
  `meetnroll_url_gestion` via `CourseAdminSite.index(extra_context=…)`.

### 5.5 Durée de l'appel

L'appel est **synchrone** dans la requête de l'admin, ce qui est acceptable pour un clic
ponctuel. Attention toutefois : côté Meet and Roll, le téléchargement du logo s'exécute en
`on_commit`, **dans la même requête HTTP**, avec un délai de 10 s. Avec un délai client de
10 s, enduroller pourrait conclure à un échec alors que la course est bien créée. Le nouveau
clic serait sans danger (idempotent), mais le message serait trompeur. Proposition : délai
client de 30 s (Q5).

## 6. Tests (`inscriptions/tests/test_meetnroll.py`, hérite de `BaseTestCase`)

Données construites avec `factories.py`, `requests` simulé (`unittest.mock.patch`), aucun appel
réseau.

- `message_course` : correspondance complète des champs, logo de l'édition prioritaire sur
  celui de la course, `url_inscription` (lien externe ou URL d'enduroller), `enduroller_active`
  reflète `Course.active` et non `Edition.active`, `validation` absente, catégories ordonnées
  par `id`.
- `valider_message` : chaque ligne du tableau du §5.3.
- `synchroniser_course` : 201 et 200 enregistrent `meetnroll_uid`, les catégories orphelines
  produisent un avertissement, et le 400, le 401, le 422, le 429, le timeout et le JSON invalide
  lèvent chacun une `ErreurMeetnroll` avec le bon message.
- Vue :
  - intégration inactive : 404 ;
  - GET : 405 ;
  - utilisateur non accrédité : 403 ;
  - organisateur : appel et redirection avec message ;
  - superuser : autorisé.
- Gabarit : bouton absent sans configuration, libellé « Ouvrir » ou « Mettre à jour » selon
  `meetnroll_uid`, lien de gestion présent une fois l'édition liée.
- `EditionForm` : une nouvelle édition ne reprend pas `meetnroll_uid`.
- Test de bout en bout manuel (pas d'e2e automatisé entre les deux dépôts) : les deux stacks
  en local, création, mise à jour, puis vérification dans l'admin Meet and Roll.

## 7. Documentation et livraison

- `docs/wiki/meetnroll.md` (et `mkdocs.yml`) : à quoi sert la bourse, le bouton, l'invitation,
  la publication et les champs à compléter sur Meet and Roll (âge maximum pour les catégories
  « Junior », patins, épreuve).
- `CLAUDE.md` : une ligne dans l'architecture (intégration Meet and Roll, client
  `inscriptions/meetnroll.py`, seul sens d'appel : enduroller vers Meet and Roll).
- Déploiement : variables dans l'environnement de production, `MEETNROLL_URL` et
  `INTEGRATION_API_KEY` identiques des deux côtés, puis `ENDUROLLER_URL` et
  `INTEGRATION_SECRET` côté Meet and Roll (obligatoires pour que son API réponde).
- Une branche `feature/meetnroll-course`, trois commits : client et message, migration et vue,
  puis gabarit et documentation.

Petites évolutions **côté Meet and Roll**, facultatives :

- renvoyer aussi `uid` et `url_gestion` dans `CourseEndurollerOut`, pour ne pas déduire l'uid
  de l'URL (Q4) ;
- déplacer le téléchargement du logo dans le worker (canal Channels) pour ne plus allonger la
  réponse (Q5).

## 8. Décisions

Toutes les propositions ont été retenues (20/12/2026).

| # | Question | Décision |
|---|---|---|
| Q1 | Livrer le module de signature et les vecteurs de test de la fiche 7.1 maintenant ? | **Non** : rien dans ce périmètre ne signe de lien. On le livrera avec la 7.3 ; seuls `MEETNROLL_URL` et `INTEGRATION_API_KEY` sont nécessaires |
| Q2 | Adresse d'invitation : celle de l'utilisateur qui clique, ou `edition.email_contact` ? | Celle de l'utilisateur (choix de la fiche 7.2), affichée dans le message de confirmation. Option : un champ prérempli modifiable dans une petite page de confirmation |
| Q3 | Synchronisation automatique à l'enregistrement de l'édition ou des catégories ? | **Non** pour cette tâche (bouton manuel) ; on pourra l'ajouter plus tard via le worker |
| Q4 | Déduire l'uid de l'URL renvoyée, ou faire renvoyer `uid` par Meet and Roll ? | Ajouter `uid` à la réponse de Meet and Roll (deux lignes et `api-check`), avec un repli sur le dernier segment de l'URL |
| Q5 | Délai de l'appel ? | 30 s côté enduroller ; à terme, logo en asynchrone côté Meet and Roll |
| Q6 | Qui voit le bouton ? | Organisateurs accrédités (rôle non vide) et superusers, comme `est_organisateur`. Pas les autres rôles d'accréditation |
| Q7 | Bouton disponible pour une édition passée (`date` < aujourd'hui) ? | Masqué : Meet and Roll n'a aucun intérêt pour une course terminée |
