"""Client de l'integration Meet and Roll (bourse aux equipiers).

Seul sens d'appel : enduroller vers Meet and Roll (API serveur a serveur, cle en Bearer).
Meet and Roll n'appelle jamais enduroller. Sans `MEETNROLL_URL` ni `INTEGRATION_API_KEY`,
l'integration est inactive : aucun bouton, et la vue d'admin repond 404.

Spec : docs/meetnroll-integration-plan.md ; cote Meet and Roll : fiches 7.1 et 7.2
(`integration/api.py`, `integration/courses.py` du depot meetnroll).
"""
import logging
import time
from datetime import date
from urllib.parse import quote, urlparse

import requests
from django.conf import settings
from django.contrib.sites.models import Site
from django.urls import reverse

logger = logging.getLogger(__name__)

CODE_MAX = 50  # Categorie.code cote Meet and Roll

LIBELLES = {
    'nom': 'Nom',
    'organisateur': 'Organisateur',
    'ville': 'Ville',
    'pays': 'Pays',
    'url': 'URL',
    'url_inscription': "Lien d'inscription",
    'description': 'Description',
    'date_course': 'Date',
    'date_fermeture_inscriptions': 'Date de fermeture des inscriptions',
    'date_age': 'Date calcul âges',
    'email_invitation': "E-mail d'invitation",
}
LIBELLES_CATEGORIE = {
    'code': 'code',
    'nom': 'nom',
    'description': 'description',
    'min_equipiers': "nombre minimum d'équipiers",
    'max_equipiers': "nombre maximum d'équipiers",
    'min_age': 'âge minimum',
    'sexe': 'sexe',
}


class ErreurMeetnroll(Exception):
    """Erreur lisible par l'organisateur ; `details` : une ligne par probleme."""

    def __init__(self, message, details=()):
        super().__init__(message)
        self.message = message
        self.details = list(details)


def integration_active():
    return bool(settings.MEETNROLL_URL and settings.INTEGRATION_API_KEY)


def bouton_visible(edition, user):
    """Bouton de creation / mise a jour : integration active, organisateur (ou superuser),
    edition pas encore passee."""
    from .models import est_organisateur
    return (integration_active() and edition.date >= date.today()
            and (user.is_superuser or est_organisateur(user, edition.key)))


def _url_meetnroll(chemin):
    return '%s/%s' % (settings.MEETNROLL_URL.rstrip('/'), chemin.lstrip('/'))


def url_gestion(edition):
    """Espace du proprietaire sur Meet and Roll (la page publique repond 404 tant que la
    course n'est pas activee et publiee)."""
    if not (integration_active() and edition.meetnroll_uid):
        return None
    return _url_meetnroll('mes-courses/%s' % quote(edition.meetnroll_uid))


def url_publique(edition):
    if not (integration_active() and edition.meetnroll_uid):
        return None
    return _url_meetnroll('courses/%s' % quote(edition.meetnroll_uid))


def appeler(methode, chemin, json=None):
    """(statut HTTP, corps JSON ou None). Leve ErreurMeetnroll si Meet and Roll est injoignable."""
    url = _url_meetnroll('api/v1/integration/' + chemin.lstrip('/'))
    debut = time.monotonic()
    try:
        reponse = requests.request(
            methode, url, json=json, timeout=settings.MEETNROLL_TIMEOUT,
            headers={
                'Authorization': 'Bearer %s' % settings.INTEGRATION_API_KEY,
                'Accept': 'application/json',
                'User-Agent': 'enduroller',
            })
    except requests.Timeout as erreur:
        logger.warning('Meet and Roll %s %s : delai depasse', methode, chemin)
        raise ErreurMeetnroll(
            "Meet and Roll n'a pas répondu à temps. Réessayez : un nouvel envoi ne crée "
            "pas de doublon.") from erreur
    except requests.RequestException as erreur:
        logger.warning('Meet and Roll %s %s : %s', methode, chemin, erreur)
        raise ErreurMeetnroll("Meet and Roll est injoignable. Réessayez plus tard.") from erreur
    logger.info('Meet and Roll %s %s : %s (%.2fs)', methode, chemin, reponse.status_code,
                time.monotonic() - debut)
    try:
        corps = reponse.json()
    except ValueError:
        corps = None
    return reponse.status_code, corps


def _absolue(chemin):
    if chemin.startswith(('http://', 'https://')):
        return chemin
    return 'https://%s%s' % (Site.objects.get_current().domain, chemin)


def message_course(edition, user):
    """Corps du PUT /courses/<cle> : l'edition, sa course et les categories choisies a l'etape
    de selection (`Categorie.meetnroll`). Jamais la fonction de validation JavaScript, les prix,
    les dossards ni les transpondeurs."""
    course = edition.course
    logo = edition.logo or course.logo
    return {
        'nom': edition.nom,
        'organisateur': course.organisateur,
        'ville': course.ville,
        'pays': course.ville2.pays if course.ville2_id else '',
        'url': course.url,
        'url_inscription': edition.lien_externe or _absolue(
            reverse('inscriptions_create', kwargs={'course_uid': edition.key})),
        'logo_url': _absolue(logo.url) if logo else '',
        'description': course.description or '',
        'date_course': edition.date.isoformat(),
        'date_fermeture_inscriptions': edition.date_fermeture.isoformat(),
        'date_age': edition.date_age.isoformat() if edition.date_age else None,
        'enduroller_active': course.active,
        'email_invitation': (user.email or '').strip(),
        'categories': [
            {
                'code': categorie.code,
                'nom': categorie.nom,
                'description': categorie.description or '',
                'min_equipiers': categorie.min_equipiers,
                'max_equipiers': categorie.max_equipiers,
                'min_age': categorie.min_age,
                'sexe': categorie.sexe or '',
            } for categorie in edition.categories.filter(meetnroll=True).order_by('id')
        ],
    }


def valider_message(message):
    """Contraintes de Meet and Roll plus strictes que celles d'enduroller, verifiees avant
    l'appel pour donner un message precis. Liste vide si tout va bien."""
    erreurs = []
    if not message['email_invitation']:
        erreurs.append("Renseignez une adresse e-mail sur votre compte enduroller : "
                       "l'invitation Meet and Roll y sera envoyée.")
    if not message['categories']:
        erreurs.append('Sélectionnez au moins une catégorie à proposer dans la bourse.')
    if message['date_fermeture_inscriptions'] > message['date_course']:
        erreurs.append("La date de fermeture des inscriptions doit précéder la date de la course.")
    vus = set()
    for categorie in message['categories']:
        code = categorie['code']
        if code in vus:
            erreurs.append('Code de catégorie en double : %s.' % code)
        vus.add(code)
        if len(code) > CODE_MAX:
            erreurs.append('Catégorie %s : code trop long pour Meet and Roll (%d caractères '
                           'au maximum).' % (code, CODE_MAX))
        if categorie['min_equipiers'] < 1 or categorie['min_equipiers'] > categorie['max_equipiers']:
            erreurs.append("Catégorie %s : nombre d'équipiers incohérent (minimum %s, "
                           "maximum %s)." % (code, categorie['min_equipiers'],
                                             categorie['max_equipiers']))
        if categorie['min_age'] is not None and categorie['min_age'] < 0:
            erreurs.append('Catégorie %s : âge minimum négatif.' % code)
    return erreurs


def _libelle(champ):
    if champ.startswith('categories.'):
        prefixe, _sep, sous_champ = champ.rpartition('.')
        return 'Catégorie %s : %s' % (prefixe[len('categories.'):],
                                      LIBELLES_CATEGORIE.get(sous_champ, sous_champ))
    return LIBELLES.get(champ, champ)


def _erreur(statut, corps):
    """Reponse d'erreur de Meet and Roll -> ErreurMeetnroll."""
    corps = corps if isinstance(corps, dict) else {}
    if statut == 400 and isinstance(corps.get('detail'), dict):
        details = []
        for champ, messages in corps['detail'].items():
            for texte in (messages if isinstance(messages, list) else [messages]):
                details.append(texte if champ == '__all__' else
                               '%s : %s' % (_libelle(champ), texte))
        return ErreurMeetnroll('Meet and Roll a refusé les données de la course :', details)
    if statut == 401:
        return ErreurMeetnroll("La clé d'intégration a été refusée par Meet and Roll. "
                               "Contactez l'administrateur d'enduroller.")
    if statut == 404:
        return ErreurMeetnroll("L'intégration n'est pas activée côté Meet and Roll. "
                               "Contactez l'administrateur d'enduroller.")
    if statut == 422 and isinstance(corps.get('detail'), list):
        details = ['%s : %s' % ('.'.join(str(p) for p in d.get('loc', [])[1:]), d.get('msg', ''))
                   for d in corps['detail'] if isinstance(d, dict)]
        return ErreurMeetnroll('Meet and Roll a refusé le format du message :', details)
    if statut == 429:
        return ErreurMeetnroll("Trop d'envois vers Meet and Roll : réessayez dans une minute.")
    return ErreurMeetnroll('Erreur inattendue de Meet and Roll (code %s). Réessayez plus tard.'
                           % statut)


def synchroniser_course(edition, user):
    """Cree ou met a jour la course Meet and Roll de l'edition (idempotent par `edition.key`)
    et memorise son uid. Leve ErreurMeetnroll en cas de probleme."""
    from .models import Edition

    message = message_course(edition, user)
    erreurs = valider_message(message)
    if erreurs:
        raise ErreurMeetnroll("La bourse n'a pas été envoyée à Meet and Roll :", erreurs)
    statut, corps = appeler('PUT', 'courses/%s' % quote(edition.key, safe='/'), message)
    if statut not in (200, 201):
        raise _erreur(statut, corps)
    if not isinstance(corps, dict) or not corps.get('url'):
        raise ErreurMeetnroll('Réponse inattendue de Meet and Roll. Réessayez plus tard.')
    uid = corps.get('uid') or urlparse(corps['url']).path.rstrip('/').rpartition('/')[2]
    if uid and uid != edition.meetnroll_uid:
        # update() plutot que save() : pas d'effet de bord sur l'edition ni sa course
        Edition.objects.filter(pk=edition.pk).update(meetnroll_uid=uid)
        edition.meetnroll_uid = uid
    return {
        'creee': statut == 201,
        'statut': corps.get('statut', ''),
        'uid': uid,
        'orphelines': corps.get('categories_orphelines') or [],
        'email': message['email_invitation'],
        'active': message['enduroller_active'],
    }
