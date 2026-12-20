# -*- coding: utf-8 -*-
from collections import defaultdict, Counter
from operator import itemgetter
from django.utils.translation import gettext_lazy as _
from django_countries.fields import CountryField
from django.conf import settings
from django.template.loader import render_to_string
from django.core.validators import RegexValidator
from django.template import Template, Context
import os, re, json, sys
from django.db import models, transaction
from django.db.models.query import prefetch_related_objects
from datetime import datetime, date, timedelta
from decimal import Decimal
from django.utils.safestring import mark_safe
from django.contrib.auth.models import User
from django.contrib.postgres.fields import ArrayField
from django.db.models import Count, Sum, Value, F, Q, When, Case, Prefetch, Func, Min, Avg
from django.db.models.expressions import RawSQL
from django.db.models.functions import Coalesce, Lower
from django.contrib.sites.models import Site
from .utils import send_mail, ChallengeInscriptionEquipe
from django import forms
from django.contrib.contenttypes.models import ContentType
from django_resized import ResizedImageField
from pathlib import Path
import logging
import traceback
import pytz
import uuid
from Levenshtein import distance

logger = logging.getLogger(__name__)

class NoPlaceLeftException(Exception):
    pass

class InvalidTranspondeurFileException(Exception):
    pass

class DuplicateTranspondeurException(Exception):
    def __init__(self, doublons):
        self.doublons = doublons
        super().__init__(doublons)

class NotEnoughTranspondeursException(Exception):
    def __init__(self, requis, fournis):
        self.requis = requis
        self.fournis = fournis
        super().__init__(requis, fournis)

SEXE_CHOICES = (
    ('H', _(u'Homme')),
    ('F', _(u'Femme')),
)

MIXITE_CHOICES = (
    ('H', _(u'Homme')),
    ('F', _(u'Femme')),
    ('HX', _(u'Homme ou Mixte')),
    ('FX', _(u'Femme ou Mixte')),
    ('X', _(u'Mixte')),
    ('', _(u'Sans critères')),
)

JUSTIFICATIF_CHOICES = (
    ('licence',    _(u'Licence FFRS')),
    ('certificat', _(u'Certificat médical')),
)

ROLE_CHOICES = (
    ('', _(u'Accès interdit')),
    ('admin', _(u'Administrateur')),
    ('organisateur', _(u'Organisateur')),
    ('validateur', _(u'Validateur')),
)

REGION_NORMALISATION = {
    'Alsace': 'Grand-Est',
    'Alsace-Champagne-Ardenne-Lorraine': 'Grand-Est',
    'Champagne-Ardenne': 'Grand-Est',
    'Lorraine': 'Grand-Est',
    'Grand Est': 'Grand-Est',
    'Aquitaine': 'Nouvelle-Aquitaine',
    'Aquitaine-Limousin-Poitou-Charentes': 'Nouvelle-Aquitaine',
    'Limousin': 'Nouvelle-Aquitaine',
    'Poitou': 'Nouvelle-Aquitaine',
    'Charentes': 'Nouvelle-Aquitaine',
    'New Aquitaine': 'Nouvelle-Aquitaine',
    'Auvergne': 'Auvergne-Rhône-Alpes',
    'Rhône-Alpes': 'Auvergne-Rhône-Alpes',
    'Bourgogne': 'Bourgogne-Franche-Comté',
    'Franche-Comté': 'Bourgogne-Franche-Comté',
    'Burgundy': 'Bourgogne-Franche-Comté',
    'Languedoc': 'Occitanie',
    'Roussillon': 'Occitanie',
    'Languedoc-Roussillon': 'Occitanie',
    'Occitania': 'Occitanie',
    'Pays-de-la-Loire': 'Pays de la Loire',
    'Centre': 'Centre-Val de Loire',
    'Centre-Loire Valley': 'Centre-Val de Loire',
    'Brittany': 'Bretagne',
    'Corsica': 'Corse',
    'Ile-de-France': 'Île-de-France',
    'Lower Normandy': 'Normandie',
    'Upper Normandy': 'Normandie',
    'Normandy': 'Normandie',
    'Rouen': 'Normandie',
    'Province apostolique de Normandie': 'Normandie',
    "Provence-Alpes-Côte d'Azur": "Provence-Alpes-Côte-d'Azur",
    'Picardy': 'Hauts-de-France',
    'Picardie': 'Hauts-de-France',
    'Nord-Pas-de-Calais': 'Hauts-de-France',
    'Nord-Pas-de-Calais and Picardy': 'Hauts-de-France',
}

PAYS_INCONNU = '?'

#class Chalenge(model.Model):
#    nom = models.CharField(_('Nom'), max=200)

def normalize_club(club):
    club = club.upper().strip()
    table = {
        u'': u'Aucun',
        u'-': u'Aucun',
        u'INDÉPENDANT': u'Aucun',
        u'INDéPENDANT': u'Aucun',
    }
    return table.get(club, club)

# Premiers segments d'URL deja utilises par le site : interdits comme uid de course.
UIDS_RESERVES = frozenset((
    'admin', 'course', 'account', 'i18n', 'jsi18n', 'challenges', 'organisteurs',
    'blank.gif', 'countries.json', 'static', 'media', 'documentation', '__debug__',
))


def valide_uid_course(valeur):
    """L'uid d'une course est le premier segment de ses URLs : il ne doit ni etre
    reserve, ni etre l'ancien uid d'une edition (les anciennes URLs sont redirigees)."""
    from django.core.exceptions import ValidationError
    if valeur in UIDS_RESERVES:
        raise ValidationError(_("Cet identifiant est réservé."), code='reserve')
    if Edition.objects.filter(legacy_uid=valeur).exists():
        raise ValidationError(_("Cet identifiant est déjà utilisé par une ancienne édition."), code='legacy')


COURSE_UID_VALIDATOR = RegexValidator(regex="^[a-z0-9]{3,}$", message=_("Ne doit contenir que des lettres ou des chiffres"))
EDITION_UID_VALIDATOR = RegexValidator(regex="^[a-z0-9][a-z0-9-]*$", message=_("Ne doit contenir que des lettres minuscules, des chiffres ou des tirets"))

# Champs portes par la Course (l'evenement annuel) et exposes en lecture/ecriture
# par chaque Edition via des proprietes (voir Edition.__init_subclass__ plus bas).
COURSE_FIELDS = (
    'organisateur', 'ville', 'ville2', 'url',
    'paypal', 'frais_paypal_inclus',
    'stripe_secret', 'stripe_public', 'stripe_endpoint_secret', 'frais_stripe_inclus',
    'helloasso_organisation', 'helloasso_id', 'helloasso_secret', 'helloasso_sandbox',
    'ordre', 'adresse', 'description',
)


class Course(models.Model):
    """Evenement annuel (ex. « 6 Heures de Paris »). Les occurrences datees sont
    les `Edition`. Porte l'identite, les informations de paiement et les acces."""
    nom                 = models.CharField(_(u'Nom'), max_length=200)
    uid                 = models.CharField(_(u'uid'), max_length=200, validators=[COURSE_UID_VALIDATOR, valide_uid_course], unique=True)
    organisateur        = models.CharField(_(u'Organisateur'), max_length=200)
    ville               = models.CharField(_(u'Ville'), max_length=200)
    ville2              = models.ForeignKey('Ville', null=True, blank=True, on_delete=models.SET_NULL, related_name='+', verbose_name=_('Localisation'), help_text=_("Origine du calcul des distances dans les statistiques. Renseignée automatiquement d'après la ville (France) ; à modifier pour une course à l'étranger."))
    url                 = models.URLField(_(u'URL'))
    logo                = ResizedImageField(_('Logo'), size=[600,600], force_format=None, keep_meta=False, quality=85, upload_to='logo', null=True, blank=True)
    paypal              = models.EmailField(_(u'Adresse paypal'), blank=True)
    frais_paypal_inclus = models.BooleanField(_(u'Frais paypal inclus'))
    stripe_secret       = models.CharField(_('Stripe Secret Key'), max_length=200, blank=True, null=True)
    stripe_public       = models.CharField(_('Stripe Public Key'), max_length=200, blank=True, null=True)
    stripe_endpoint_secret = models.CharField(_('Stripe End Point Secret'), max_length=200, blank=True, null=True)
    frais_stripe_inclus = models.BooleanField(_(u'Frais stripe inclus'))
    helloasso_organisation = models.CharField(_('HelloAsso organization name'), max_length=200, blank=True, null=True)
    helloasso_id        = models.CharField(_('HelloAsso clientId'), max_length=200, blank=True, null=True)
    helloasso_secret    = models.CharField(_('HelloAsso clientSecret'), max_length=200, blank=True, null=True)
    helloasso_sandbox   = models.BooleanField(_('HelloAsso sandbox'))
    ordre               = models.CharField(_(u'Ordre des chèques'), max_length=200)
    adresse             = models.TextField(_(u'Adresse'), blank=True)
    active              = models.BooleanField(_(u'Activée'), default=False)
    description         = models.TextField(_('Description'), blank=True, help_text=_("Texte de présentation affiché sur la page de la course, à côté du logo, avant la liste des éditions."))
    archive             = models.BooleanField(_('Archivée'), default=False, help_text=_("Course sans édition récente, listée dans « Anciennes courses ». Désactivé automatiquement à la création d'une nouvelle édition."))

    def __str__(self):
        return self.nom

    @property
    def paiement_internet(self):
        return self.paypal or self.stripe_secret or self.helloasso_organisation

    @property
    def derniere_edition(self):
        return self.editions.order_by('-date').first()

    def charge_editions_publiees(self, editions=None):
        """Renseigne `editions_publiees` (editions actives, par date) et les
        raccourcis utilises par l'accueil : `editions_ouvertes` (inscriptions en cours),
        `prochaine_edition` (la plus proche a venir, ou en cours), `derniere_edition_publiee`."""
        if editions is None:
            editions = self.editions.filter(active=True).order_by('date')
        self.editions_publiees = list(editions)
        for edition in self.editions_publiees:
            edition.course = self  # evite une requete par edition pour course.active
        aujourdhui = date.today()
        self.editions_ouvertes = [e for e in self.editions_publiees if e.ouverte and not e.fermee]
        a_venir = [e for e in self.editions_publiees if e.date >= aujourdhui]
        self.prochaine_edition = (
            min(self.editions_ouvertes, key=lambda e: abs((e.date - aujourdhui).days)) if self.editions_ouvertes
            else (a_venir[0] if a_venir else None))
        self.derniere_edition_publiee = self.editions_publiees[-1] if self.editions_publiees else None
        return self

    def save(self, *args, **kwargs):
        if not self.pk:
            send_mail(
                subject='Nouvelle course %s' % self.nom,
                body="""%s.
""" % self.nom,
                to=(('', settings.CONTACT_MAIL), ),
                content_type='plain',
            )
        elif self.active and not Course.objects.get(pk=self.pk).active:
            edition = self.derniere_edition
            if edition:
                send_mail(
                    subject='Votre course %s est activée' % self.nom,
                    body="""Votre course %s est activée.
Les inscriptions pourront commencer à la date que vous avez choisi.
""" % self.nom,
                    to=[edition.email_contact],
                    content_type='text',
                )
        if not self.ville2_id and self.ville:
            self.ville2 = lookup_ville(self.ville, '', 'FR')
        super().save(*args, **kwargs)


def _course_property(nom):
    def getter(self):
        return getattr(self.course, nom)

    def setter(self, valeur):
        setattr(self.course, nom, valeur)
        self._course_modifiee = True
    return property(getter, setter)


class Edition(models.Model):
    course              = models.ForeignKey(Course, related_name='editions', on_delete=models.CASCADE)
    nom                 = models.CharField(_(u'Nom'), max_length=200)
    uid                 = models.CharField(_(u'uid'), max_length=200, validators=[EDITION_UID_VALIDATOR], help_text=_("Identifiant de l'édition dans l'adresse internet, par exemple l'année (2026). Unique pour une course."))
    legacy_uid          = models.CharField(_('uid historique'), max_length=200, unique=True, null=True, blank=True, editable=False)
    date                = models.DateField(_(u'Date'))
    url_reglement       = models.URLField(_(u'URL Réglement'))
    email_contact       = models.EmailField(_(u'Email contact'))
    logo                = ResizedImageField(_('Logo'), size=[600,600], force_format=None, keep_meta=False, quality=85, upload_to='logo', null=True, blank=True)
    fond_dossard        = models.ImageField(_(u'Image de fond des dossards'), upload_to='fond_dossard', null=True, blank=True)
    date_ouverture      = models.DateField(_(u"Date d'ouverture des inscriptionss"))
    dates_augmentation  = ArrayField(models.DateField(), default=list, null=True, blank=True, verbose_name=_("Date d'augmentation des tarifs"))
    date_fermeture      = models.DateField(_(u"Date de fermeture des inscriptions"))
    date_age            = models.DateField(_(u"Date calcul ages"), default=None, blank=True, null=True, help_text=_('Date à utiliser pour le calcul des ages. Laisser vide pour utiliser la date de la course'))
    limite_participants = models.DecimalField(_(u"Limite du nombre de participants"), max_digits=6, decimal_places=0)
    delai_paiement      = models.IntegerField(_('Délai de paiement avant annulation'), default=31, help_text=_('En jours. Ce délai est affiché purement à titre indicatif. La suppression devra être faite manuellement (ou pas).'))
    active              = models.BooleanField(_(u'Activée'), default=False)
    distance            = models.DecimalField(_(u'Distance d\'un tour (en km)'), max_digits=6, decimal_places=3, blank=True, null=True)
    texte_accueil       = models.TextField(_('Texte d\'accueil'), blank=True, null=True)
    lien_externe        = models.URLField(_('Lien inscription externe'), blank=True, null=True)
    meetnroll_uid       = models.CharField(_('uid Meet and Roll'), max_length=100, blank=True, default='', editable=False, help_text=_("Course Meet and Roll (bourse aux équipiers) liée à cette édition, renseignée par le bouton de l'admin."))

    TRANSPONDEUR_MODE_EQUIPE = 'equipe'
    TRANSPONDEUR_MODE_EQUIPIER = 'equipier'
    TRANSPONDEUR_MODE_CHOICES = (
        (TRANSPONDEUR_MODE_EQUIPE, _(u"Par équipe (non nominatif)")),
        (TRANSPONDEUR_MODE_EQUIPIER, _(u"Par équipier (nominatif)")),
    )
    transpondeur_mode   = models.CharField(_(u"Mode d'assignation des transpondeurs"),
                                            max_length=10, choices=TRANSPONDEUR_MODE_CHOICES,
                                            null=True, blank=True)

    _course_modifiee = False

    class Meta:
        unique_together = (('course', 'uid'), )

    @property
    def key(self):
        """Identifiant d'URL « course/edition », passe aux vues dans `course_uid`."""
        return '%s/%s' % (self.course.uid, self.uid)

    for _nom in COURSE_FIELDS:
        locals()[_nom] = _course_property(_nom)
    del _nom
    ville2_id = _course_property('ville2_id')

    @property
    def paiement_internet(self):
        return self.course.paiement_internet

    @property
    def ouverte(self):
        return self.active and self.course.active and self.date_ouverture <= date.today()

    @property
    def fermee(self):
        return not self.active or not self.course.active or self.date_fermeture <= date.today()

    @property
    def dernier_jour_inscription(self):
        return self.date_fermeture - timedelta(days=1)

    @property
    def augmentations(self):
        """Dates de changement de tarif (liste triee, jamais None)."""
        return sorted(self.dates_augmentation or [])

    @property
    def dernier_jour_tarif_reduit(self):
        d = date.today()
        for date_augmentation in self.augmentations:
            if date_augmentation > d:
                return date_augmentation - timedelta(days=1)
        return None

    @property
    def dernier_jours_tarif_reduit(self):
        return [ date_augmentation - timedelta(days=1)
            for date_augmentation in self.augmentations]

    @property
    def date_augmentation(self):
        return self.augmentations[0] if self.augmentations else None

    def save(self, *args, **kwargs):
        if not self.uid:
            base = candidat = str(self.date.year)
            autres = Edition.objects.filter(course_id=self.course_id).exclude(pk=self.pk)
            n = 2
            while autres.filter(uid=candidat).exists():  # ex. 3h et 6h la meme annee
                candidat = '%s-%d' % (base, n)
                n += 1
            self.uid = candidat
        if not self.pk and self.course.archive:  # nouvelle edition : la course sort des archives
            self.course.archive = False
            self._course_modifiee = True
        if self._course_modifiee:
            self.course.save()
            self._course_modifiee = False
        super().save(*args, **kwargs)

    def __str__(self):
        return '%s (%s)' % (self.nom, self.date)

    def send_mail(self, nom, instances):
        mail = TemplateMail.objects.select_related('course').get(course=self, nom=nom)
        mail.send(instances)

    @property
    def date_certificat(self):
        return self.date - timedelta(days=365)

    @property
    def date_certificat_3ans(self):
        return self.date - timedelta(days=365 * 3)

    def stats(self):
        model_stats = {
            "equipes": 0,
            "equipiers": 0,
            "hommes": 0,
            "femmes": 0,
            "paiement": 0,
            "prix": 0,
            "reste_a_payer": 0,
            "nbcertifenattente": 0,
            "documents": 0,
            "documents_electroniques": 0,
            "documents_attendus": 0,
            "p": 0,
            "pc": 0,
            "pi": 0,
            "pe": 0,
            "pv": 0,
            "ip": 0,
            "ipc": 0,
            "ipi": 0,
            "ipe": 0,
            "ipv": 0,
        }
        for categorie in Categorie.objects.all():
            model_stats[categorie.code] = 0
        result = {
            "categories": {},
            "jours": {},
            "pays": {},
            "course": model_stats.copy(),
            "clubs": {},
        }

        equipes = (Equipe.objects.filter(course=self)
            .annotate(
                equipiers_count=Count('equipier'),
                verifier_count=Coalesce(Sum(Case(When(equipier__verifier=True, then=Value(1)), default=Value(0), output_field=models.IntegerField())), Value(0)),
                licence_manquantes_count=Coalesce(Sum(Case(When(equipier__licence_manquante=True, then=Value(1)), default=Value(0), output_field=models.IntegerField())), Value(0)),
                certificat_manquants_count=Coalesce(Sum(Case(When(equipier__certificat_manquant=True, then=Value(1)), default=Value(0), output_field=models.IntegerField())), Value(0)),
                autorisation_manquantes_count=Coalesce(Sum(Case(When(equipier__autorisation_manquante=True, then=Value(1)), default=Value(0), output_field=models.IntegerField())), Value(0)),
                valide_count=Coalesce(Sum(Case(When(equipier__valide=True, then=Value(1)), default=Value(0), output_field=models.IntegerField())), Value(0)),
                erreur_count=Coalesce(Sum(Case(When(equipier__erreur=True, then=Value(1)), default=Value(0), output_field=models.IntegerField())), Value(0)),
                hommes_count=Coalesce(Sum(Case(When(equipier__homme=True, then=Value(1)), default=Value(0), output_field=models.IntegerField())), Value(0)),
            ).select_related('categorie', 'gerant_ville2')
            .prefetch_related('equipier_set')
            .prefetch_related('equipier_set__equipe')
            .prefetch_related('equipier_set__equipe__course')
        )
        montants_equipes = {
            equipe.id: equipe._montant_paiements
            for equipe in Equipe.objects.filter(course=self).annotate(
                _montant_paiements=Sum(Case(When(paiements__paiement__montant__isnull=False, then=F('paiements__montant')), default=Value(0), output_field=models.DecimalField(max_digits=7, decimal_places=2))),
                _offert=Sum(Case(When(paiements__paiement__type='offert', then=Value(1)), default=Value(0), output_field=models.IntegerField()))
            )
        }
        tz = pytz.timezone('Europe/Paris')
        for equipe in equipes:
            equipe._montant_paiements = montants_equipes[equipe.id]
            stats = model_stats.copy()
            keys = {
                "categories": equipe.categorie_id and equipe.categorie.code or '',
                "jours": (equipe.date.astimezone(tz).date() - self.date_ouverture).days,
                "pays":    PAYS_INCONNU,
                "clubs": normalize_club(equipe.club),
            }
            if equipe.gerant_ville2:
                keys['pays'] = equipe.gerant_ville2.pays
                if equipe.gerant_ville2.pays == 'FR':
                    keys['pays'] = REGION_NORMALISATION.get(equipe.gerant_ville2.region, equipe.gerant_ville2.region)


            stats['equipes'] = 1
            stats['equipiers'] = equipe.equipiers_count
            stats['hommes'] = equipe.hommes_count
            stats['femmes'] = equipe.equipiers_count - equipe.hommes_count
            token = ''
            if not equipe.paiement_complet():
                token += 'i'
                stats['ip'] += 1
            else:
                stats['p'] += 1
            token += 'p';
            if equipe.verifier():
                token += 'v'
            else:
                if equipe.dossier_complet_auto() == False:
                    token += "e"
                elif equipe.dossier_complet_auto() == None:
                    token += "i"
                else:
                    token += 'c'
            stats[token] = 1

            stats['paiement'] = float(equipe.montant_paiements)
            stats['prix'] = float(equipe.prix_reel)
            stats['reste_a_payer'] = float(equipe.reste_a_payer)
            stats['nbcertifenattente'] = equipe.licence_manquantes_count + equipe.certificat_manquants_count + equipe.autorisation_manquantes_count
            if equipe.categorie_id:
                stats[equipe.categorie.code] += 1

            for key, index in keys.items():
                if index not in result[key]:
                    result[key][index] = model_stats.copy();
                    if equipe.gerant_ville2:
                        if key == 'pays':
                            result[key][index]['pays'] = equipe.gerant_ville2.pays

                for stat, value in stats.items():
                    result[key][index][stat] += value
            for stat, value in stats.items():
                result['course'][stat] += value

        result['villes'] = [
            {
                'nom': ville.nom,
                'pays': ville.pays,
                'lat': float(ville.lat),
                'lng': float(ville.lng),
                'count': ville.count,
            } for ville in Ville.objects.filter(equipe__course=self).annotate(count=Coalesce(Sum('equipe__nombre'), Value(0)))
            if ville.count > 0 ]
        result['villes'].sort(key=itemgetter('nom'))
        result['villes'].sort(key=itemgetter('count'), reverse=True)
        result['origine'] = None
        if self.course.ville2_id:
            result['origine'] = {
                'nom': self.ville2.nom,
                'lat': float(self.ville2.lat),
                'lng': float(self.ville2.lng),
            }

        result['course']['paiements_par_type'] = {
            row['paiement__type']: row['n']
            for row in (PaiementRepartition.objects
                .filter(equipe__course=self, paiement__montant__isnull=False)
                .values('paiement__type')
                .annotate(n=Count('equipe', distinct=True)))
        }

        result['course']['documents'] = 0
        result['course']['documents_electroniques'] = 0
        result['course']['documents_attendus'] = 0
        result['course']['licencies'] = 0
        for equipier in Equipier.objects.filter(equipe__course=self).select_related('equipe', 'equipe__course'):
            if equipier.piece_jointe_valide:
                result['course']['documents'] += 1
                if equipier.piece_jointe:
                    result['course']['documents_electroniques'] += 1
            else:
                result['course']['documents_attendus'] += 1
            if equipier.age() < 18:
                if equipier.autorisation_valide:
                    result['course']['documents'] += 1
                    if equipier.autorisation:
                        result['course']['documents_electroniques'] += 1
                else:
                    result['course']['documents_attendus'] += 1
            if equipier.justificatif == 'licence':
                result['course']['licencies'] +=1

        return result

    def equipiers_commun(self, course2):
        equipiers = Equipier.objects.annotate(
            n=Unaccent(Lower(RegexpReplace('nom', Value('[ -]\\+'), Value(' ')))),
            p=Unaccent(Lower(RegexpReplace('prenom', Value('[ -]\\+'), Value(' ')))),
        )
        equipiers1 = equipiers.filter(equipe__course=self)
        if isinstance(course2, Edition):
            equipiers2 = equipiers.filter(equipe__course=course2)
        else:
            equipiers2 = equipiers.filter(equipe__course__in=course2)

        doublons = defaultdict(lambda: [])
        for e in equipiers1:
            if e.numero > e.equipe.nombre:
                continue
            for e2 in equipiers2:
                if e2.numero > e2.equipe.nombre:
                    continue
                if distance(e.n, e2.n) < 3 and distance(e.p, e2.p) < 3:
                    doublons[e].append(e2)

        return doublons

    def assign_transpondeurs(self, mode, codes):
        """codes : liste de str dans l'ordre du fichier, déjà validée (ASCII, non vide,
        strip) par parse_transpondeurs_file(). Régénère entièrement les Transpondeur de
        la course : équipes ou équipiers (selon `mode`), dans l'ordre des dossards,
        reçoivent chacun le nombre de transpondeurs de leur catégorie, en consommant les
        codes dans l'ordre ; les codes restants sont créés non assignés."""
        doublons = {code for code, n in Counter(codes).items() if n > 1}
        if doublons:
            raise DuplicateTranspondeurException(doublons)

        if mode == Edition.TRANSPONDEUR_MODE_EQUIPE:
            unites = list(self.equipe_set.order_by('numero').select_related('categorie'))
            compte = lambda e: e.categorie.nombre_transpondeurs
        else:
            unites = [
                equipier
                for equipe in self.equipe_set.order_by('numero').select_related('categorie')
                for equipier in equipe.equipier_set.filter(numero__lte=equipe.nombre).order_by('numero')
            ]
            compte = lambda eq: eq.equipe.categorie.nombre_transpondeurs

        total_requis = sum(compte(u) for u in unites)
        if total_requis > len(codes):
            raise NotEnoughTranspondeursException(total_requis, len(codes))

        with transaction.atomic():
            self.transpondeurs.all().delete()
            self.transpondeur_mode = mode
            self.save(update_fields=['transpondeur_mode'])

            objs = []
            i = 0
            for u in unites:
                for _n in range(compte(u)):
                    objs.append(Transpondeur(
                        course=self, ordre=i + 1, numero=codes[i],
                        equipe=u if mode == Edition.TRANSPONDEUR_MODE_EQUIPE else None,
                        equipier=u if mode == Edition.TRANSPONDEUR_MODE_EQUIPIER else None,
                    ))
                    i += 1
            for code in codes[i:]:
                i += 1
                objs.append(Transpondeur(course=self, ordre=i, numero=code))
            Transpondeur.objects.bulk_create(objs)

def edition_lookup(key, prefixe=''):
    """Filtres ORM pour la cle d'URL « course/edition » ; `prefixe` est le chemin
    depuis le modele filtre vers l'Edition (ex. 'course__' pour une Equipe)."""
    uid_course, sep, uid_edition = key.partition('/')
    if not sep:
        # ancien uid d'edition (sans '/') : encore present dans d'anciens liens/formulaires
        return {prefixe + 'legacy_uid': key}
    return {prefixe + 'course__uid': uid_course, prefixe + 'uid': uid_edition}


def est_organisateur(user, key):
    """`user` est organisateur accredite (role non vide) de la course de la cle « course/edition »."""
    if not user or not user.is_authenticated:
        return False
    return user.accreditations.filter(course__uid=key.partition('/')[0]).exclude(role='').exists()


def get_edition(key, queryset=None):
    from django.shortcuts import get_object_or_404
    if queryset is None:
        queryset = Edition.objects.all()
    return get_object_or_404(queryset.select_related('course'), **edition_lookup(key))


class Categorie(models.Model):
    course          = models.ForeignKey(Edition, related_name='categories', on_delete=models.CASCADE)
    nom             = models.CharField(_(u'Nom'), max_length=200)
    code            = models.CharField(_(u'Code'), max_length=200)
    prices_base     = ArrayField(models.DecimalField(max_digits=7, decimal_places=2), default=list, verbose_name=_("Prix de base") )
    prices_equipier = ArrayField(models.DecimalField(max_digits=7, decimal_places=2), default=list, verbose_name=_("Prix par équipier") )
    min_equipiers   = models.IntegerField(_(u"Nombre minimum d'équipiers"))
    max_equipiers   = models.IntegerField(_(u"Nombre maximum d'équipiers"))
    min_age         = models.IntegerField(_(u'Age minimum'), default=12)
    sexe            = models.CharField(_(u'Sexe'), max_length=2, choices=MIXITE_CHOICES, blank=True)
    validation      = models.TextField(_(u'Validation function (javascript)'))
    numero_debut    = models.IntegerField(_(u'Numero de dossard (début)'), default=0)
    numero_fin      = models.IntegerField(_(u'Numero de dossard (fin)'), default=0)
    description     = models.TextField(_('Description'), blank=True, null=True)
    ajouter_nombre  = models.BooleanField(_(u'Numero de dossard (ajouter le nombre d\'équipiers)'), default=False)
    nombre_transpondeurs = models.PositiveIntegerField(
        _(u"Nombre de transpondeurs (par équipe ou par équipier selon le mode de la course)"),
        default=1)
    couleur_dossard = models.CharField(_(u'Couleur du dossard'), max_length=30, default='black', blank=True)
    meetnroll       = models.BooleanField(
        _('Envoyée à Meet and Roll'), default=True, editable=False,
        help_text="Catégorie proposée dans la bourse aux équipiers Meet and Roll, choisie à l'étape "
                  "de sélection avant chaque envoi (vue /course/meetnroll/).")

    def __str__(self):
        return self.code

    def prix(self, d=None, nombre=1):
        if isinstance(d, datetime):
            d = d.date()
        d = d or date.today()
        prix_base = self.prices_base[0] if len(self.prices_base) else 0
        prix_equipier = self.prices_equipier[0] if len(self.prices_equipier) else 0
        for (i, date_augmentation) in enumerate(self.course.augmentations):
            if date_augmentation <= d and len(self.prices_base) > i + 1:
                prix_base = self.prices_base[i + 1]
            if date_augmentation <= d and len(self.prices_equipier) > i + 1:
                prix_equipier = self.prices_equipier[i + 1]
        return prix_base + nombre * prix_equipier

    def price_base(self, d=None):
        if isinstance(d, datetime):
            d = d.date()
        d = d or date.today()
        prix_base = self.prices_base[0] if len(self.prices_base) else 0
        for (i, date_augmentation) in enumerate(self.course.augmentations):
            if date_augmentation <= d and len(self.prices_base) > i + 1:
                prix_base = self.prices_base[i + 1]
        return prix_base

    def price_equipier(self, d=None):
        if isinstance(d, datetime):
            d = d.date()
        d = d or date.today()
        prix_equipier = self.prices_equipier[0] if len(self.prices_equipier) else 0
        for (i, date_augmentation) in enumerate(self.course.augmentations):
            if date_augmentation <= d and len(self.prices_equipier) > i + 1:
                prix_equipier = self.prices_equipier[i + 1]
        return prix_equipier

    def get_prefix(self, nombre):
        if not self.ajouter_nombre:
            return 0
        return int(str(nombre) + '0' * len(str(self.numero_fin)))

    def prices(self):
        base = list(self.prices_base)
        equipier = list(self.prices_equipier)
        dates = len(self.course.augmentations) + 1
        lastBase = base[-1] if len(base) else 0
        for i in range(len(base), dates):
            base.append(lastBase)
        lastEquipier = equipier[-1] if len(equipier) else 0
        for i in range(len(equipier), dates):
            equipier.append(lastEquipier)
        return zip(base, equipier)


class Ville(models.Model):
    lat      = models.DecimalField(max_digits=10, decimal_places=7)
    lng      = models.DecimalField(max_digits=10, decimal_places=7)
    nom      = models.CharField(max_length=200)
    region   = models.CharField(max_length=200)
    pays     = models.CharField(max_length=200)

class CodePostal(models.Model):
    """Referentiel local (GeoNames, CC BY 4.0) utilise par `lookup_ville`.
    Rempli par `manage.py import_codes_postaux`."""
    pays           = models.CharField(max_length=2)
    code_postal    = models.CharField(max_length=20)
    nom            = models.CharField(max_length=200)
    nom_normalise  = models.CharField(max_length=200)
    region         = models.CharField(max_length=200, blank=True)
    departement    = models.CharField(max_length=200, blank=True)
    lat            = models.DecimalField(max_digits=10, decimal_places=7)
    lng            = models.DecimalField(max_digits=10, decimal_places=7)

    class Meta:
        indexes = [
            models.Index(fields=['pays', 'code_postal']),
            models.Index(fields=['pays', 'nom_normalise']),
        ]

    def __str__(self):
        return '%s %s %s' % (self.pays, self.code_postal, self.nom)


def lookup_ville(nom, cp, pays):
    """Ville (commune) correspondant a une adresse, resolue hors-ligne via `CodePostal`
    (voir `inscriptions/geocoding.py`). `None` si la localisation n'est pas fiable."""
    from .geocoding import nom_affichage, trouver
    resultat = trouver(nom, cp, pays)
    if resultat is None:
        return None
    nom_ville = nom_affichage(resultat.nom)
    ville = Ville.objects.filter(nom=nom_ville, pays=resultat.pays, region=resultat.region).first()
    if ville:
        return ville
    return Ville.objects.create(
        nom=nom_ville, pays=resultat.pays, region=resultat.region, lat=resultat.lat, lng=resultat.lng)

class Equipe(models.Model):
    nom                = models.CharField(_(u"Nom d'équipe"), max_length=30)
    club               = models.CharField(_(u'Club'), max_length=30, blank=True)
    gerant_nom         = models.CharField(_(u'Nom'), max_length=200)
    gerant_prenom      = models.CharField(_(u'Prénom'), max_length=200)
    gerant_adresse1    = models.CharField(_(u'Adresse'), max_length=200, blank=True)
    gerant_adresse2    = models.CharField(_(u'Adresse 2'), max_length=200, blank=True)
    gerant_ville       = models.CharField(_(u'Ville'), max_length=200)
    gerant_code_postal = models.CharField(_(u'Code postal'), max_length=200)
    gerant_pays        = models.CharField(_(u'Pays'), max_length=2, default='FR')
    gerant_email       = models.EmailField(_(u'e-mail'), max_length=200)
    password           = models.CharField(_(u'Mot de passe'), max_length=200, blank=True)
    gerant_telephone   = models.CharField(_(u'Téléphone'), max_length=200, blank=True)
    categorie          = models.ForeignKey(Categorie, on_delete=models.CASCADE)
    course             = models.ForeignKey(Edition, on_delete=models.CASCADE)
    nombre             = models.IntegerField(_(u"Nombre d'équipiers"))
    prix               = models.DecimalField(_(u'Prix'), max_digits=5, decimal_places=2)
    dossier_complet    = models.BooleanField(_(u'Dossier complet'), null=True)
    date               = models.DateTimeField(_(u"Date d'insciption"), auto_now_add=True)
    commentaires       = models.TextField(_(u'Commentaires'), blank=True)
    gerant_ville2      = models.ForeignKey(Ville, null=True, on_delete=models.SET_NULL)
    numero             = models.IntegerField(_(u'Numéro'))
    date_facture       = models.DateField(_('Date facture'), blank=True, null=True)
    tours              = models.IntegerField(_('Nombre de tours'), blank=True, null=True)
    penalite           = models.IntegerField(_('Pénalité'), default=0)
    penalite_info      = models.CharField(_('Info pénalité'), max_length=255, blank=True, default='')
    temps              = models.DecimalField(_('Temps (en secondes)'), max_digits=9, decimal_places=3, null=True, blank=True)
    position_generale  = models.IntegerField(_('Position générale'), blank=True, null=True)
    position_categorie = models.IntegerField(_('Position catégorie'), blank=True, null=True)
    extra              = models.JSONField(default=dict)
    verrou             = models.BooleanField(_('Equipe verrouillée (modifiable uniquement par l\'organisateur)'), default=False)

    class Meta:
        unique_together = ( ('course', 'numero'), )

    def __str__(self):
        return u'%s - %s - %s - %s' % (self.numero, self.course.key, self.categorie, self.nom)

    def licence_manquantes(self):
        return [equipier for equipier in self.equipier_set.all() if equipier.numero <= self.numero and equipier.licence_manquante]

    def certificat_manquantes(self):
        return [equipier for equipier in self.equipier_set.all() if equipier.numero <= self.numero and equipier.certificat_manquant]

    def autorisation_manquantes(self):
        return [equipier for equipier in self.equipier_set.all() if equipier.numero <= self.numero and equipier.autorisation_manquante]

    def verifier(self):
        if hasattr(self, 'verifier_count'):
            return self.verifier_count > 0
        return len([equipier for equipier in self.equipier_set.all().filter(numero__lte=self.nombre) if equipier.verifier]) > 0

    def dossier_complet_auto(self):
        if hasattr(self, 'erreur_count'):
            if self.erreur_count > 0:
                return False
        elif len([equipier for equipier in self.equipier_set.filter(numero__lte=self.nombre) if equipier.erreur]) > 0:
            return False
        if hasattr(self, 'valide_count'):
            if self.valide_count < self.nombre:
                return None
        elif len([equipier for equipier in self.equipier_set.filter(numero__lte=self.nombre) if not equipier.valide]) > 0:
            return None
        return True

    @property
    def prix_reel(self):
        if self.offert:
            return Decimal(0)
        return self.prix

    @property
    def offert(self):
        if hasattr(self, '_offert'):
            return self._offert
        return self.paiements.filter(paiement__type='offert').count() > 0

    @property
    def montant_paiements(self):
        if hasattr(self, '_montant_paiements'):
            return self._montant_paiements or Decimal(0)
        return self.paiements.filter(paiement__montant__isnull=False).aggregate(sum=Sum('montant'))['sum'] or Decimal(0)

    @property
    def montant_frais(self):
        if hasattr(self, '_montant_frais'):
            return self._montant_frais or Decimal(0)
        return self.paiements.filter(paiement__montant__isnull=False).aggregate(sum=Sum('montant_frais'))['sum'] or Decimal(0)

    @property
    def reste_a_payer(self):
        return self.prix_reel - self.montant_paiements

    def paiement_complet(self):
        return self.montant_paiements >= self.prix_reel

    @property
    def paiements_en_attente(self):
        return Decimal('0.00');
        # return self.paiements.filter(montant__isnull=True).aggregate(sum=Sum('strip_charge__amount'))['sum'] or Decimal(0)

    def paiement_complet_en_attente(self):
        montant = self.montant_paiements
        montant += self.paiements_en_attente
        return montant >= self.prix_reel

    @property
    def ordered_paiements(self):
        return self.paiements.select_related('paiement').order_by('paiement__date')

    def facture(self):
        lines = [
            {
                'quantite': 1,
                'label': '%s - %s' % (self.categorie.code, self.categorie.nom),
                'prix_unitaire': self.categorie.prix(self.date, self.nombre),
                'prix': self.categorie.prix(self.date, self.nombre),
            },
        ]
        extra_equipiers = self.equipier_set.values('extra')
        for extra in self.course.extra.exclude(type='text'):
            values = []
            if extra.page == 'Equipier':
                values = [ v['extra'][extra.getId()] for v in extra_equipiers if extra.getId() in v['extra'] ]
            else:
                if extra.getId() in self.extra:
                    values.append(self.extra[extra.getId()])
            if extra.type == 'checkbox' and extra.price(self.date):
                values = [ v for v in values if v ]
                if len(values):
                    lines.append({
                        'quantite': len(values),
                        'label': extra.label,
                        'prix_unitaire': extra.price(self.date),
                        'prix': extra.price(self.date) * len(values),
                    })
            else:
                options = defaultdict(int)
                for value in values:
                    options[value] += 1
                for option, count in options.items():
                    price = extra.getPriceByValue(self.date, option)
                    if price:
                        lines.append({
                            'quantite': count,
                            'label': '%s - %s' % (extra.label, option),
                            'prix_unitaire': price,
                            'prix': price * count,
                        })
        return lines

    def save(self, *args, **kwargs):
        if self.id:
            if not self.verrou and self.course.date >= date.today():
                prefix = self.categorie.get_prefix(self.nombre)
                if not (self.categorie.numero_debut + prefix <= self.numero <= self.categorie.numero_fin + prefix):
                    self.numero = self.getNumero()
                    try:
                        self.send_mail('changement_numero')
                    except Exception as e:
                        traceback.print_exc()
                    try:
                        self.send_admin_mail('changement_numero_admin')
                    except Exception as e:
                        traceback.print_exc()
        else:
            if not self.numero:
                self.numero = self.getNumero()

        origine = getattr(self, '_adresse_gerant_origine', None)
        adresse = self._adresse_gerant()
        change = origine is not None and origine != adresse
        if change or (not self.gerant_ville2_id and getattr(self, '_adresse_gerant_tentee', None) != adresse):
            self._adresse_gerant_tentee = adresse
            ville = lookup_ville(self.gerant_ville, self.gerant_code_postal, self.gerant_pays)
            if ville is not None:  # introuvable : on garde la ville precedente (peut-etre saisie a la main)
                self.gerant_ville2 = ville
        result = super(Equipe, self).save(*args, **kwargs)
        self._adresse_gerant_origine = self._adresse_gerant()
        return result


    def _adresse_gerant(self):
        return (self.gerant_ville, self.gerant_code_postal, self.gerant_pays)

    @classmethod
    def from_db(cls, db, field_names, values):
        instance = super().from_db(db, field_names, values)
        # permet a save() de re-geocoder quand l'adresse du gerant change
        champs = ('gerant_ville', 'gerant_code_postal', 'gerant_pays')
        if all(c in instance.__dict__ for c in champs):  # pas de champ differe (.only/.defer)
            instance._adresse_gerant_origine = instance._adresse_gerant()
        return instance

    def send_mail(self, nom):
        self.course.send_mail(nom, [self])

    def send_admin_mail(self, template):
        """Notification a l'organisateur : rend directement `mails/<template>.html`
        (pas de TemplateMail) et l'envoie a l'adresse de contact de la course."""
        course = self.course
        message = render_to_string('mails/%s.html' % template, {
            'instance': self,
            'ROOT_URL': 'https://%s' % Site.objects.get_current(),
        })
        mail = Mail(
            course=course,
            template=None,
            equipe=self,
            emetteur=course.email_contact,
            destinataires=[course.email_contact],
            bcc=[],
            sujet='[%s] %s - %s - %s' % (course.key, self.categorie, self.numero, self.nom),
            message=message,
        )
        mail.save()
        mail.send()

    def getNumero(self):
        prefix = self.categorie.get_prefix(self.nombre)
        start = self.categorie.numero_debut + prefix
        end = self.categorie.numero_fin + prefix

        res = Equipe.objects.raw("""SELECT e1.id as id, e1.numero as numero FROM inscriptions_equipe e1 
                LEFT JOIN inscriptions_equipe e2 ON e1.numero=e2.numero-1 AND e1.course_id=e2.course_id
                WHERE e1.course_id=%s AND e1.numero>=%s AND e1.numero<=%s AND e2.numero IS NULL ORDER BY 2 LIMIT 1""", 
                [self.course.id, start, end])
        res = list(res)

        if len(res) == 0 or res[0].numero == None:
            numero = start
        else:
            numero = res[0].numero + 1
        if numero > end:
            raise NoPlaceLeftException
        return numero

    @property
    def date_annulation(self):
        return min(self.date.date() + timedelta(days=self.course.delai_paiement), self.course.date)

    def temps_humain(self):
        if not self.temps:
            return ''
        s = []
        t = self.temps
        while t:
            f = ('%06' if not s else '%02') if t > 60 else '%'
            f += 'd' if s else '.3f'
            s.append(f % (t % 60))
            t = (t // 60).to_integral()
        s.reverse()
        return ':'.join(s)

    def cookie_key(self):
        return 'code_%s' % self.id

    def tours_total(self):
        return self.tours + self.penalite if self.tours is not None else None

    def distance(self):
        tours_total = self.tours_total()
        return tours_total * self.course.distance if tours_total and self.course.distance else None

    def vitesse(self):
        tours_total = self.tours_total()
        return tours_total * self.course.distance / self.temps * 3600 if tours_total and self.temps and self.course.distance else 0

def equipier_piece_jointe_filename(instance, filename):
    name = instance.justificatif
    pj = Path(filename)
    dest = Path('course_%d' % instance.equipe.course_id) / ('equipe_%s_%s' % (instance.equipe.id, instance.equipe.password))
    new_pj = dest / ('%s_%s%s' % (name, instance.numero, pj.suffix))
    return new_pj

def equipier_autorisation_filename(instance, filename):
    name = 'autorisation'
    pj = Path(filename)
    dest = Path('course_%d' % instance.equipe.course_id) / ('equipe_%s_%s' % (instance.equipe.id, instance.equipe.password))
    new_pj = dest / ('%s_%s%s' % (name, instance.numero, pj.suffix))
    return new_pj

class Equipier(models.Model):
    CERTIFICAT_HELP = _("""Si vous le pouvez, scannez le certificat et ajoutez le en pièce jointe (formats PDF ou JPEG).
Vous pourrez aussi le télécharger plus tard, ou l'envoyer par courrier (%(link)s). Votre certificat doit avoir moins d'un an au moment de la course.""")
    LICENCE_HELP = _("""Si vous le pouvez, scannez la licence et ajoutez la en pièce jointe (formats PDF ou JPEG).
Vous pourrez aussi le télécharger plus tard, ou l'envoyer par courrier.""")
    AUTORISATION_HELP = _("""Si vous le pouvez, scannez l'autorisation et ajoutez la en pièce jointe (formats PDF ou JPEG).
Vous pourrez aussi la télécharger plus tard, ou l'envoyer par courrier (%(link)s)""")
    DATE_DE_NAISSANCE_HELP = _("""Chaque équipier doit avoir plus de %(min_age)s ans au %(date)s.""")
    JUSTIFICATIF_HELP = _("""Chaque équipier doit avoir un certificat médical de moins d'un an ou une licence FFRS en cours de validité pour participer.""")

    numero            = models.IntegerField(_(u'Numéro'))
    equipe            = models.ForeignKey(Equipe, on_delete=models.CASCADE)
    nom               = models.CharField(_(u'Nom'), max_length=200)
    prenom            = models.CharField(_(u'Prénom'), max_length=200, blank=True)
    sexe              = models.CharField(_(u'Sexe'), max_length=1, choices=SEXE_CHOICES)
    date_de_naissance = models.DateField(_(u'Date de naissance'), help_text=DATE_DE_NAISSANCE_HELP)
    autorisation      = models.FileField(_(u'Autorisation parentale'), upload_to=equipier_autorisation_filename , blank=True, help_text=AUTORISATION_HELP)
    autorisation_valide  = models.BooleanField(_(u'Autorisation parentale valide'), null=True)
    justificatif      = models.CharField(_(u'Justificatif'), max_length=15, choices=JUSTIFICATIF_CHOICES, help_text=JUSTIFICATIF_HELP)
    num_licence       = models.CharField(_(u'Numéro de licence'), max_length=15, blank=True)
    piece_jointe      = models.FileField(_(u'Certificat ou licence'), upload_to=equipier_piece_jointe_filename, blank=True)
    piece_jointe_valide  = models.BooleanField(_(u'Certificat ou licence valide'), null=True)
    extra             = models.JSONField(default=dict)

    # Pre-calculated fields
    verifier               = models.BooleanField(_(u'Verifier'), editable=False)
    licence_manquante      = models.BooleanField(_(u'Licence manquante'), editable=False)
    certificat_manquant    = models.BooleanField(_(u'Certificat manquant'), editable=False)
    autorisation_manquante = models.BooleanField(_(u'Autorisation manquante'), editable=False)
    valide                 = models.BooleanField(_(u'Valide'), editable=False)
    erreur                 = models.BooleanField(_(u'Erreur'), editable=False)
    homme                  = models.BooleanField(_(u'Homme'), editable=False)

    def age(self, today=None):
        if not today:
            today = self.equipe.course.date_age or self.equipe.course.date
        try: 
            birthday = self.date_de_naissance.replace(year=today.year)
        except ValueError: # raised when birth date is February 29 and the current year is not a leap year
            birthday = self.date_de_naissance.replace(year=today.year, day=self.date_de_naissance.day-1)
        return today.year - self.date_de_naissance.year - (birthday > today)

    def __str__(self):
        return u'%d%d %s %s' % (self.equipe.numero, self.numero, self.nom, self.prenom)

    def save(self, *args, **kwargs):
        if self.id:
            original = Equipier.objects.get(id=self.id)
            if (original.nom != self.nom or 
                original.prenom != self.prenom or
                original.piece_jointe != self.piece_jointe):
                self.piece_jointe_valide = None
            if (original.nom != self.nom or 
                original.prenom != self.prenom or
                original.autorisation != self.autorisation):
                self.autorisation_valide = None
        piece_jointe_manquante = (
                (not self.piece_jointe and self.piece_jointe_valide != True) or 
                (bool(self.piece_jointe) and self.piece_jointe_valide == False)
            )
        autorisation_manquante = (
                (not self.autorisation and self.autorisation_valide != True) or
                (bool(self.autorisation) and self.autorisation_valide == False)
            )
        self.licence_manquante = self.justificatif == 'licence' and piece_jointe_manquante
        self.certificat_manquant = self.justificatif == 'certificat' and piece_jointe_manquante
        self.autorisation_manquante = self.age() < 18 and autorisation_manquante
        self.verifier = ((bool(self.piece_jointe) and self.piece_jointe_valide == None) or
                         (self.age() < 18 and bool(self.autorisation) and self.autorisation_valide == None))
        self.erreur = self.piece_jointe_valide == False or (self.age() < 18 and self.autorisation_valide == False)
        self.valide = self.piece_jointe_valide == True and (self.age() >= 18 or self.autorisation_valide == True)
        self.homme = self.sexe == 'H'

        super(Equipier, self).save(*args, **kwargs)

    def dossard(self):
        return self.equipe.numero * 10 + self.numero

    def send_mail(self, nom):
        self.course.send_mail(nom, [self])

    def tours_info(self):
        if not hasattr(self, '_tours_info'):
            self._tours_info = self.tours.aggregate(count=Count('duree'), duree_total=Sum('duree'), duree_moyenne=Avg('duree'), best=Min('duree'))
        return self._tours_info

    def distance(self):
        return self.tours_info()['count'] * self.equipe.course.distance if self.tours and self.equipe.course.distance else None

    def vitesse(self):
        return self.tours_info()['count'] * self.equipe.course.distance / self.tours_info()['duree_total'] * 3600 if self.tours_info()['duree_total'] and self.equipe.course.distance else 0

class ExtraQuestion(models.Model):
    PAGE_CHOICES = (
        ('Equipe', _(u"Gerant d'équipe")),
        ('Equipier', _(u'Equipier')),
        ('Categorie', _(u'Page finale')),
    )
    TYPE_CHOICES = (
        ('text', _('Texte')),
        ('radio', _('Liste')),
        ('list', _('Liste déroulante')),
        ('checkbox', _('Case à cocher')),
    )
    course = models.ForeignKey(Edition, related_name='extra', on_delete=models.CASCADE)
    page = models.CharField(_('Rattaché à'), max_length=20, choices=PAGE_CHOICES)
    type = models.CharField(max_length=200, choices=TYPE_CHOICES)
    label = models.CharField(max_length=200)
    help_text = models.TextField(_('Texte d\'aide'), blank=True, default='')
    prices = ArrayField(models.DecimalField(max_digits=7, decimal_places=2), default=list, verbose_name=_("Prix"))
    required = models.BooleanField()

    def price(self, d=None):
        if isinstance(d, datetime):
            d = d.date()
        d = d or date.today()
        price = self.prices[0] if len(self.prices) else 0
        for (i, date_augmentation) in enumerate(self.course.augmentations):
            if date_augmentation <= d and len(self.prices) > i + 1:
                price = self.prices[i + 1]
        return price

    def getPriceByValue(self, d, value):
        if self.type == 'text':
            return None
        if self.type == 'checkbox' and self.price(d):
            return self.price(d) if value else None
        if not hasattr(self, '_choices_prices'):
            self._choice_prices = { x.label: x.price(d) for x in self.choices.all() }
        return self._choice_prices.get(value, None)


    def getField(self):
        choices = map(lambda x: (str(x), x.text()), self.choices.order_by('order'))
        if self.type == 'text':
            field = forms.CharField(label=self.label, required=self.required, help_text=self.help_text)
        if self.type == 'radio':
            field = forms.ChoiceField(label=self.label, required=self.required, help_text=self.help_text, choices=choices, widget=forms.RadioSelect())
        if self.type == 'list':
            field = forms.ChoiceField(label=self.label, required=self.required, help_text=self.help_text, choices=choices)
        if self.type == 'checkbox':
            label = self.label
            price = self.price()
            if price:
                label = '%s (%s€)' % (self.label, price)
            field = forms.BooleanField(label=label, required=self.required, help_text=self.help_text)
        return {
            self.getId(): field,
        }

    def getId(self):
        return 'extra%d' % self.id

class ExtraQuestionChoice(models.Model):
    question = models.ForeignKey(ExtraQuestion, related_name='choices', on_delete=models.CASCADE)
    label = models.CharField(_('Label'), max_length=200)
    prices = ArrayField(models.DecimalField(max_digits=7, decimal_places=2), default=list, verbose_name=_("Prix augmenté"))
    order = models.IntegerField(default=0)

    def __str__(self):
        return self.label

    def price(self, d=None):
        if isinstance(d, datetime):
            d = d.date()
        d = d or date.today()
        price = self.prices[0] if len(self.prices) else 0
        for (i, date_augmentation) in enumerate(self.question.course.augmentations):
            if date_augmentation <= d and len(self.prices) > i + 1:
                price = self.prices[i + 1]
        return price

    def text(self):
        price = self.price()
        if price:
            return '%s (%s€)' % (self.label, price)
        return self.label


def parse_transpondeurs_file(f):
    raw = f.read()
    try:
        text = raw.decode('ascii')
    except UnicodeDecodeError:
        raise InvalidTranspondeurFileException(_(u"Le fichier doit être encodé en ASCII (caractère non-ASCII détecté)."))

    codes = []
    for line in text.splitlines():
        code = line.strip()
        if not code:
            continue
        if not all(0x20 <= ord(c) <= 0x7E for c in code):
            raise InvalidTranspondeurFileException(_(u"Le fichier contient des caractères non affichables."))
        codes.append(code)
    return codes


class Transpondeur(models.Model):
    course   = models.ForeignKey(Edition, related_name='transpondeurs', on_delete=models.CASCADE)
    ordre    = models.PositiveIntegerField(_(u'Ordre'))
    numero   = models.CharField(_(u'Numéro de transpondeur'), max_length=50)
    equipe   = models.ForeignKey(Equipe, null=True, blank=True,
                                  related_name='transpondeurs', on_delete=models.SET_NULL)
    equipier = models.ForeignKey(Equipier, null=True, blank=True,
                                  related_name='transpondeurs', on_delete=models.SET_NULL)

    class Meta:
        unique_together = (('course', 'ordre'), ('course', 'numero'))
        ordering = ['ordre']

    def __str__(self):
        return self.numero

    def assigne_a(self):
        if self.equipe_id:
            return _(u'Équipe %(numero)s (%(nom)s)') % {'numero': self.equipe.numero, 'nom': self.equipe.nom}
        if self.equipier_id:
            return _(u'Équipier — dossard %(dossard)s (%(nom)s %(prenom)s)') % {
                'dossard': self.equipier.dossard(),
                'nom': self.equipier.nom,
                'prenom': self.equipier.prenom,
            }
        return _(u'— non assigné —')


class Accreditation(models.Model):
    user = models.ForeignKey(User, related_name='accreditations', on_delete=models.CASCADE)
    course = models.ForeignKey(Course, related_name='accreditations', on_delete=models.CASCADE)
    role = models.CharField(_("Role"), max_length=20, choices=ROLE_CHOICES, default='', blank=True)
    class Meta:
        unique_together = (('user', 'course'), )

    def save(self, *args, **kwargs):
        if self.role and self.id  and not Accreditation.objects.get(id=self.id).role:
            edition = self.course.derniere_edition
            send_mail(
                subject='[%s] Accès autorisé' % self.course.uid,
                body="""Votre demande d'accès à la course %s est acceptée.
Connectez vous sur enduroller pour y accéder.
""" % self.course.nom,
                to=[self.user.email],
                reply_to=[edition.email_contact] if edition else [],
                content_type='text',
            )
        super().save(*args, **kwargs)

class TemplateMail(models.Model):
    course = models.ForeignKey(Edition, on_delete=models.CASCADE)
    nom = models.CharField(_('Nom'), max_length=200)
    bcc = models.CharField(_(u'Copie cachée à'), max_length=1000, blank=True)
    sujet = models.CharField(_('Sujet'), max_length=200)
    message = models.TextField(_('Message'))
    class Meta:
        unique_together= ( ('course', 'nom'), )

    def __str__(self):
        return self.nom

    def send(self, instances):
        mails = []
        if isinstance(instances, list):
            prefetch_related_objects(instances, 'equipier_set')
        elif hasattr(instances, 'prefetch_related'):
            instances.prefetch_related('equipier_set')
        for instance in instances:
            # les equipiers n'ont pas d'adresse e-mail : tout part vers le gerant de l'equipe
            dests = { instance.gerant_email }

            context = Context({
                "instance": instance,
                'ROOT_URL': 'https://%s' % Site.objects.get_current(),
            })
            subject = Template(self.sujet).render(context)
            message = Template(self.message).render(context)

            bcc = []
            if self.bcc:
                bcc = re.split('[,; ]+', self.bcc)
            m = Mail(
                course=self.course,
                template=self,
                equipe=instance if isinstance(instance, Equipe) else None,
                emetteur=self.course.email_contact,
                destinataires=list(dests),
                bcc=bcc,
                sujet=subject,
                message=message,
            )
            m.save()
            m.send()

class Mail(models.Model):
    course = models.ForeignKey(Edition, on_delete=models.CASCADE)
    template = models.ForeignKey(TemplateMail, null=True, on_delete=models.SET_NULL)
    equipe = models.ForeignKey(Equipe, null=True, on_delete=models.SET_NULL)
    emetteur = models.EmailField()
    destinataires = ArrayField(models.EmailField())
    bcc = ArrayField(models.EmailField(), blank=True)
    sujet = models.CharField(max_length=200)
    message = models.TextField()
    date = models.DateTimeField(auto_now=True)
    uid = models.CharField(max_length=200)
    error = models.TextField(_('Erreur d\'envoi'), max_length=200, null=True, blank=True)
    read = models.DateTimeField(_('Lu le'), null=True, default=None)

    def send(self):
        if not self.uid:
            self.uid = '%s@%s' % (uuid.uuid4().hex, Site.objects.get_current())
            self.save()
        for dest in self.destinataires:
            send_mail(
                subject=self.sujet,
                body=self.message,
                name=self.course.nom,
                to=[dest],
                bcc=self.bcc,
                reply_to=[self.emetteur,],
                message_id=self.uid,
            )

CHALLENGE_LEVENSHTEIN_DISTANCE = 3
# test:
# from inscriptions.models import *; Challenge.objects.all().delete(); c=Challenge(nom='Challenge Grand Nord 2016'); c.save(); [c.add_course(course) for course in Course.objects.filter(date__year=2016)]
class Challenge(models.Model):
    MODE_CHOICES = (
        ('nord2017', _('Points / Participations (égalités possibles)')),
        ('nord2018', _('Points / Participations / Distance')),
    )

    nom = models.CharField(max_length=200)
    uid = models.CharField(_(u'uid'), max_length=200, validators=[RegexValidator(regex="^[a-z0-9]{3,}$", message=_("Ne doit contenir que des lettres ou des chiffres"))], unique=True)
    logo = models.ImageField(_('Logo'), upload_to='logo', null=True, blank=True)
    courses = models.ManyToManyField(Edition, blank=True, related_name='challenges')
    active = models.BooleanField(_(u'Activée'), default=False)
    mode = models.CharField(max_length=20, choices=MODE_CHOICES)

    def add_course(self, course, course_categories=None):
        if course in self.courses.all():
            course_categories = course_categories or { c: c.categories.filter(course=course) for c in self.categories.all() }
            self.del_course(course)
        else:
            course_categories = course_categories or { c: [c] for c in course.categories.all() }
        for c in self.categories.all():
            if c in course_categories:
                c.categories.add(*course_categories[c])
        prefetch_related_objects([self], 'categories')
        prefetch_related_objects([self], 'categories__categories')
        print(self.categories.all()[0].categories.filter(course=course))
        equipes_skiped = [ equipe for equipe in course.equipe_set.select_related('categorie').prefetch_related(Prefetch('equipier_set', Equipier.objects.filter(numero__lte=F('equipe__nombre')))) if not self.inscription_equipe(equipe) ]
        self.compute_course(course)
        return equipes_skiped

    def del_course(self, course):
        course_categories = course.categories.all();
        for c in self.categories.all():
            c.categories.remove(*course_categories)
        EquipeChallenge.objects.filter(equipe__course=course, participation__challenge=self).delete()
        self.participations.annotate(c=Count('equipes')).filter(c=0).delete()


    def compute_course(self, course):
        points = [None, 15, 12, 10, 8, 6, 5, 4, 3, 2, ]
        equipes = EquipeChallenge.objects.filter(
                participation__challenge=self,
                equipe__course=course,
                equipe__position_generale__isnull=False
            ).order_by('equipe__position_generale').prefetch_related('participation__categorie')
        positions = defaultdict(lambda: 1)
        for equipe in equipes:
            pos = positions[equipe.participation.categorie]
            equipe.position = pos
            equipe.points = points[pos] if pos < len(points) else 1
            equipe.save()
            positions[equipe.participation.categorie] += 1

    def compute_challenge(self):
        cats = defaultdict(lambda: 0)
        if self.mode == 'nord2017': 
            courses_points = [ ('position_%d' % c.id, Sum(Case(When(equipes__equipe__course=c, then='equipes__equipe__position_generale'), default=Value(0), output_field=models.IntegerField()))) for c in self.courses.order_by('date') ]
            previous_position = defaultdict(lambda: None)
            for p in self.participations.select_related('categorie').annotate(p=Sum('equipes__points'), c=Count('equipes'), **dict(courses_points)).order_by('-p', '-c', *[k for k, v in courses_points]):
                if p.c == 0:
                    continue
                pp = previous_position[p.categorie.code]
                print(p.categorie.code, p.equipes.all()[0].equipe.nom, p.position)
                if not pp or pp.p != p.p or pp.c != p.c:
                    cats[p.categorie.code] += 1
                else: # equality
                    if [k for k, v in courses_points if getattr(p, k) and getattr(pp, k)]:
                        print ('course commune');
                        cats[p.categorie.code] += 1

                previous_position[p.categorie.code] = p
                p.position = cats[p.categorie.code]
                p.save()
        elif self.mode == 'nord2018':
            for p in self.participations.select_related('categorie').annotate(p=Sum('equipes__points'), c=Count('equipes'), d=Sum(F('equipes__equipe__course__distance') * F('equipes__equipe__tours'), output_field=models.DecimalField())).order_by('-p', '-c', '-d'):
                if p.c == 0 or p.p == 0:
                    p.position = None
                    p.save()
                    continue
                cats[p.categorie.code] += 1
                p.position = cats[p.categorie.code]
                p.save()


    def inscription_equipe(self, equipe):
        for old_participation in self.participations.filter(equipes__equipe=equipe):
            old_participation.del_equipe(equipe)

        if not any(c for c in self.categories.prefetch_related('categories') if c.valide(equipe)):
            return None

        participations = list(self.find_participation_for_equipe(equipe).prefetch_related('challenge__categories', 'challenge__categories__categories')[:2])
        if participations:
            if len(participations) > 1:
                logger.warning('found multiple participation to challenge %s %s' % (equipe, self))
            participations[0].add_equipe(equipe=equipe)
            return participations[0]
        p = ParticipationChallenge(challenge=self)
        p.save()
        p.add_equipe(equipe=equipe)
        return p

    def find_categories(self, equipiers, categories, course):
        result = {}
        for cc in self.categories.all():
            for ec in categories:
                if not cc.valide_categorie(ec):
                    continue
                if cc.valide_equipiers(equipiers, course):
                    result[ec] = cc
                    break
        return result

    def find_participation_for_equipe(self, equipe):
        equipiers = list(equipe.equipier_set.all())
        return self.find_participation_for_equipe_raw(equipe.course, equipe.nom, equipiers, equipe.categorie)

    def find_participation_for_equipe_raw(self, course, equipe_nom, equipiers_data, categorie):
        if len(equipiers_data) == 0:
            return self.participations.none()

        participation_qs = self.participations.annotate(
            d=CompareNames('nom', Value(equipe_nom)),
        ).filter(
            Q(categorie__isnull=True) | Q(categorie__in=categorie.challenge_categories.filter(challenge=self)),
            d__lt=CHALLENGE_LEVENSHTEIN_DISTANCE,
        )

        annotate = {}
        annotate.update({
            'equipiers__nom%s' % e.numero: CompareNames('equipiers__nom', Value(e.nom))
            for e in equipiers_data
        })
        annotate.update({
            'equipiers__prenom%s' % e.numero: CompareNames('equipiers__prenom', Value(e.prenom))
            for e in equipiers_data
        })
        def match_equipier_filter(equipier):
            filtre = Q(**{
                'equipiers__nom%s__lt' % equipier.numero: CHALLENGE_LEVENSHTEIN_DISTANCE,
                'equipiers__prenom%s__lt' % equipier.numero: CHALLENGE_LEVENSHTEIN_DISTANCE,
            })
            if equipier.justificatif == 'licence':
                return Q(equipiers__num_licence=equipier.num_licence) | filtre
            return filtre

        filters = [ match_equipier_filter(e) for e in equipiers_data ]
        equipiers_qs = ParticipationEquipier.objects.filter(
            participation__in=participation_qs
        ).annotate(
            c=Count('equipiers'),
            **annotate,
        ).filter(
            Q(c__gt=0) &
            _or(*filters),
        ).values('participation__id').annotate(c=Count('id')).filter(c__gte=len(equipiers_data) / 2)
        return self.participations.filter(id__in=[ e['participation__id'] for e in equipiers_qs ])

    def test_participation(self):
        count=0
        ko=0
        dup=0
        for course in self.courses.all():
            for e in course.equipe_set.all():
                count+=1
                ps = list(self.find_participation_for_equipe(e))
                if len(ps) > 1:
                    dup+=1
                good_p=None
                for p in ps:
                    if p in [cp.participation for cp in e.challenges.select_related('participation')]:
                        good_p=p
                if e.challenges.get().participation.equipes.count() > 1:
                    if not good_p or len(ps) > 1:
                        ko+=1
                        print(course, len(ps), e.id, e, e.challenges.values('participation'), ps)

        print (count, ko, dup)

    def __str__(self):
        return self.nom

class ChallengeCategorie(models.Model):
    challenge       = models.ForeignKey(Challenge, related_name='categories', on_delete=models.CASCADE)
    nom             = models.CharField(_(u'Nom'), max_length=200)
    code            = models.CharField(_(u'Code'), max_length=200)
    min_equipiers   = models.IntegerField(_(u"Nombre minimum d'équipiers"))
    max_equipiers   = models.IntegerField(_(u"Nombre maximum d'équipiers"))
    min_age         = models.IntegerField(_(u'Age minimum'), default=12)
    sexe            = models.CharField(_(u'Sexe'), max_length=2, choices=MIXITE_CHOICES, blank=True)
    validation      = models.TextField(_(u'Validation function (javascript)'))
    categories      = models.ManyToManyField(Categorie, related_name='challenge_categories')

    def __str__(self):
        return self.code

    def valide(self, equipe):
        if not self.valide_categorie(equipe.categorie):
            return False

        return self.valide_equipiers(list(equipe.equipier_set.all()))

    def valide_categorie(self, categorie):
        return categorie in self.categories.all()

    def valide_equipiers(self, equipiers, course=None):
        if not equipiers:
            return True

        if len(equipiers) < self.min_equipiers or len(equipiers) > self.max_equipiers:
            return False
        for e in equipiers:
            if e.age(course and course.date) < self.min_age:
                return False
        sexes = [e.sexe for e in equipiers]
        if self.sexe == 'H' and 'F' in sexes:
            return False
        if self.sexe == 'F' and 'H' in sexes:
            return False
        if self.sexe == 'HX' and 'H' not in sexes:
            return False
        if self.sexe == 'FX' and 'F' not in sexes:
            return False
        if self.sexe == 'X' and ('H' not in sexes or 'F' not in sexes):
            return False
        #TODO self.validation
        return True

class ParticipationChallenge(models.Model):
    challenge = models.ForeignKey(Challenge, related_name='participations', on_delete=models.CASCADE)
    categorie = models.ForeignKey(ChallengeCategorie, related_name='participations', default=None, null=True, blank=True, on_delete=models.SET_NULL)
    position = models.IntegerField(null=True, blank=True)
    nom = models.CharField(_(u"Nom d'équipe"), max_length=30)

    def equipes_dict(self):
        return { e.equipe.course.key: e for e in self.equipes.all() }

    def add_equipe(self, equipe, points=0):
        EquipeChallenge.objects.filter(participation__challenge=self.challenge, equipe=equipe).delete()
        e = self.equipes.create(
            participation=self,
            equipe=equipe,
            points=points,
        )
        modified = False
        if not self.nom:
            self.nom = equipe.nom
            modified = True
        if not self.categorie:
            for c in self.challenge.categories.all():
                if c.valide(equipe):
                    self.categorie = c
                    modified = True
                    break
        if modified:
            self.save()

        pequipiers = list(self.equipiers.all())
        annotate = {}
        annotate.update({
            'nom%s' % e.id: CompareNames('nom', Value(e.nom))
            for e in pequipiers
        })
        annotate.update({
            'prenom%s' % e.id: CompareNames('prenom', Value(e.prenom))
            for e in pequipiers
        })
        count = 0
        for equipier in equipe.equipier_set.annotate(**annotate):
            matched_pequipier = None
            for pequipier in pequipiers:
                if equipier.num_licence == pequipier.num_licence or (
                    getattr(equipier, 'nom%s' % pequipier.id) < CHALLENGE_LEVENSHTEIN_DISTANCE and 
                    getattr(equipier, 'prenom%s' % pequipier.id) < CHALLENGE_LEVENSHTEIN_DISTANCE):
                    matched_pequipier = pequipier
                    break
            if not matched_pequipier:
                count += 1
                matched_pequipier = ParticipationEquipier(
                    nom=equipier.nom,
                    prenom=equipier.prenom,
                    sexe=equipier.sexe,
                    num_licence=equipier.num_licence,
                    participation=self,
                )
                matched_pequipier.save()
            if not matched_pequipier.num_licence and equipier.num_licence:
                matched_pequipier.num_licence = equipier.num_licence
                matched_pequipier.save()
            matched_pequipier.equipiers.add(equipier)
        logger.info('add equipe %s to participation %s, %s not matched' % (equipe, self, count))
        return e

    def del_equipe(self, equipe):
        for equipier in equipe.equipier_set.all():
            for e in self.equipiers.all():
                e.equipiers.remove(equipier)   
        self.equipiers.annotate(c=Count('equipiers')).filter(c=0).delete()
        self.equipes.filter(equipe=equipe).delete()
        if self.equipes.count() == 0:
            self.delete()

    def __str__(self):
        return 'Participation %s %s' % (self.challenge, self.nom)


class EquipeChallenge(models.Model):
    equipe = models.ForeignKey(Equipe, related_name='challenges', on_delete=models.CASCADE)
    participation = models.ForeignKey(ParticipationChallenge, related_name='equipes', on_delete=models.CASCADE)
    points = models.IntegerField()

    class Meta:
        unique_together = (('equipe', 'participation'), )

    def __str__(self):
        return 'Participation %s - %s' % (self.participation, self.equipe)

class ParticipationEquipier(models.Model):
    participation = models.ForeignKey(ParticipationChallenge, related_name='equipiers', on_delete=models.CASCADE)
    nom           = models.CharField(_(u'Nom'), max_length=200)
    prenom        = models.CharField(_(u'Prénom'), max_length=200, blank=True)
    sexe          = models.CharField(_(u'Sexe'), max_length=1, choices=SEXE_CHOICES)
    num_licence   = models.CharField(_(u'Numéro de licence'), max_length=15, blank=True)
    equipiers     = models.ManyToManyField(Equipier, related_name='particpations')

    def courses(self):
        return [ e.equipe.course for e in self.equipiers.all() ]

    def __str__(self):
        return 'ParticipationEquipier %s - %s %s' % (self.participation, self.nom, self.prenom)

def _or(*conds):
    conds = list(conds)
    res = conds.pop(0)
    while conds:
        res = res | conds.pop(0)
    return res

class Levenshtein(Func):
    function = 'levenshtein'
class Unaccent(Func):
    function = 'unaccent'
class RegexpReplace(Func):
    function = 'regexp_replace'
class CompareNames(Func):
    function = 'levenshtein'
    def __init__(self, a, b):
        self.a = a
        self.b = b
        super().__init__(
            Unaccent(Lower(RegexpReplace(a, Value('[ -]\\+'), Value(' ')))),
            Unaccent(Lower(RegexpReplace(b, Value('[ -]\\+'), Value(' '))))
        )
    def get_group_by_cols(self):
        cols = []
        for source in self._parse_expressions([self.a, self.b]):
            cols.extend(source.get_group_by_cols())
        return cols

class Paiement(models.Model):
    TYPE_CHOICES = (
        ('espèce', _('espèce')),
        ('chèque', _('chèque')),
        ('paypal', _('paypal')),
        ('stripe', _('stripe')),
        ('helloasso', _('helloasso')),
        ('virement', _('virement')),
        ('offert', _('offert')),
        ('autre', _('autre')),
    )
    MANUAL_TYPE_CHOICES = (
        ('espèce', _('espèce')),
        ('chèque', _('chèque')),
        ('virement', _('virement')),
        ('offert', _('offert')),
        ('autre', _('autre')),
    )
    date = models.DateTimeField(auto_now_add=True)
    type = models.CharField(max_length=200, choices=TYPE_CHOICES)
    montant = models.DecimalField(max_digits=7, decimal_places=2, blank=True, null=True)
    montant_frais = models.DecimalField(max_digits=7, decimal_places=2, blank=True, null=True)
    detail = models.TextField(blank=True)
    intent_id = models.CharField(max_length=200, blank=True, null=True)

    def send_equipes_mail(self):
        if self.montant:
            try:
                equipes = Equipe.objects.filter(paiements__paiement=self)
                courses = Edition.objects.filter(equipe__in=equipes).distinct()
                for course in courses:
                    mail = TemplateMail.objects.select_related('course').get(course=course, nom='paiement')
                    mail.send(equipes.filter(course=course))
            except Exception as e:
                traceback.print_exc()

    def send_admin_mail(self):
        subject = 'Paiement reçu %s' % (', '.join(str(e.equipe) for e in self.equipes.all()), )
        message = render_to_string('mails/paiement_admin.html', {
            'paiement': self,
        })
        dest = [ c.email_contact for c in Edition.objects.filter(equipe__paiements__paiement=self) ]
        send_mail(
            subject=subject,
            body=message,
            to=dest,
        )


class PaiementRepartition(models.Model):
    paiement = models.ForeignKey(Paiement, related_name='equipes', on_delete=models.CASCADE)
    equipe = models.ForeignKey(Equipe, related_name='paiements', on_delete=models.CASCADE)
    montant = models.DecimalField(max_digits=7, decimal_places=2, blank=True, null=True)
    montant_frais = models.DecimalField(max_digits=7, decimal_places=2, blank=True, null=True)

    def paye(self):
        paiements = self.equipe.paiements.all()
        if self.id:
            paiements = paiements.exclude(id=self.id)
        return paiements.aggregate(m=Sum('montant'))['m'] or Decimal('0.00')

    def reste(self):
        return self.equipe.prix_reel - self.paye()


class Tour(models.Model):
    equipier = models.ForeignKey(Equipier, related_name='tours', on_delete=models.CASCADE)
    timestamp = models.DecimalField(_('Heure (en secondes)'), max_digits=9, decimal_places=3, null=True, blank=True)
    duree = models.DecimalField(_('Duree (en secondes)'), max_digits=9, decimal_places=3, null=True, blank=True)

