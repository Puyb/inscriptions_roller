"""Integration Meet and Roll : creation / mise a jour de la bourse depuis l'admin d'une edition
(`inscriptions/meetnroll.py`, vue `CourseAdminSite.meetnroll`, docs/meetnroll-integration-plan.md).

Aucun appel reseau : `requests.request` est simule.
"""
from datetime import date, timedelta
from unittest import mock

import requests
from django.contrib.auth.models import User
from django.contrib.messages import get_messages
from django.contrib.sites.models import Site
from django.test import override_settings

from inscriptions import meetnroll
from inscriptions.factories import CategorieFactory, CourseEntiteFactory, CourseFactory, VilleFactory
from inscriptions.forms import EditionForm
from inscriptions.models import Accreditation, Categorie, Edition
from inscriptions.tests.base import BaseTestCase

ACTIVE = override_settings(MEETNROLL_URL='https://meet.test', INTEGRATION_API_KEY='cle-test')
VUE = '/course/meetnroll/'


def reponse(statut, corps=None, json_invalide=False):
    r = mock.Mock(status_code=statut)
    if json_invalide:
        r.json.side_effect = ValueError('pas du JSON')
    else:
        r.json.return_value = corps
    return r


def creee(uid='6hdp-2026', statut='proprietaire_existant', orphelines=()):
    return reponse(201, {'uid': uid, 'url': 'https://meet.test/courses/%s' % uid,
                         'statut': statut, 'categories_orphelines': list(orphelines)})


class Donnees(BaseTestCase):
    def setUp(self):
        self.course = CourseEntiteFactory(uid='6hdp', organisateur='Club', ville='Paris',
                                          url='https://6hdp.example', description='Une course')
        self.edition = CourseFactory(course=self.course, uid='2026', nom='6h de Paris 2026',
                                     active=False)
        self.user = User.objects.create_user('orga', 'orga@example.com', 'pass1234')


@ACTIVE
class MessageTest(Donnees):
    def test_correspondance(self):
        CategorieFactory(course=self.edition, code='MIX', nom='Mixte', min_equipiers=2,
                         max_equipiers=6, min_age=16, sexe='X', description=None)
        CategorieFactory(course=self.edition, code='FEM', sexe='F')
        message = meetnroll.message_course(self.edition, self.user)
        domaine = Site.objects.get_current().domain
        self.assertEqual(message['nom'], '6h de Paris 2026')
        self.assertEqual(message['organisateur'], 'Club')
        self.assertEqual(message['url'], 'https://6hdp.example')
        self.assertEqual(message['url_inscription'], 'https://%s/6hdp/2026/' % domaine)
        self.assertEqual(message['description'], 'Une course')
        self.assertEqual(message['date_course'], self.edition.date.isoformat())
        self.assertEqual(message['date_fermeture_inscriptions'],
                         self.edition.date_fermeture.isoformat())
        self.assertIsNone(message['date_age'])
        self.assertEqual(message['logo_url'], '')
        self.assertEqual(message['email_invitation'], 'orga@example.com')
        # la Course (validee par l'admin d'enduroller), pas l'Edition (publiee)
        self.assertTrue(message['enduroller_active'])
        self.assertEqual([c['code'] for c in message['categories']], ['MIX', 'FEM'])
        self.assertEqual(message['categories'][0], {
            'code': 'MIX', 'nom': 'Mixte', 'description': '', 'min_equipiers': 2,
            'max_equipiers': 6, 'min_age': 16, 'sexe': 'X'})
        self.assertNotIn('validation', str(message))
        self.assertNotIn('prices', str(message))

    def test_categories_non_choisies_exclues(self):
        CategorieFactory(course=self.edition, code='MIX')
        CategorieFactory(course=self.edition, code='FEM', meetnroll=False)
        message = meetnroll.message_course(self.edition, self.user)
        self.assertEqual([c['code'] for c in message['categories']], ['MIX'])

    def test_course_non_activee(self):
        self.course.active = False
        self.course.save()
        self.edition.refresh_from_db()
        self.assertFalse(meetnroll.message_course(self.edition, self.user)['enduroller_active'])

    def test_lien_externe_logo_pays_date_age(self):
        self.course.ville2 = VilleFactory(pays='Belgique')
        self.course.logo = 'logo/course.png'
        self.course.save()
        self.edition.lien_externe = 'https://ailleurs.example/inscription'
        self.edition.date_age = date(2026, 12, 31)
        self.edition.logo = 'logo/edition.png'
        message = meetnroll.message_course(self.edition, self.user)
        self.assertEqual(message['url_inscription'], 'https://ailleurs.example/inscription')
        self.assertEqual(message['pays'], 'Belgique')
        self.assertEqual(message['date_age'], '2026-12-31')
        self.assertTrue(message['logo_url'].startswith('https://'))
        self.assertTrue(message['logo_url'].endswith('/logo/edition.png'))
        self.edition.logo = None
        message = meetnroll.message_course(self.edition, self.user)
        self.assertTrue(message['logo_url'].endswith('/logo/course.png'))


class ValidationTest(Donnees):
    def message(self, **categorie):
        valeurs = {'code': 'MIX', 'nom': 'Mixte', 'description': '', 'min_equipiers': 1,
                   'max_equipiers': 4, 'min_age': 12, 'sexe': ''}
        valeurs.update(categorie)
        return {'email_invitation': 'a@example.com', 'date_course': '2026-06-01',
                'date_fermeture_inscriptions': '2026-05-01', 'categories': [valeurs]}

    def test_message_valide(self):
        self.assertEqual(meetnroll.valider_message(self.message()), [])

    def test_contraintes(self):
        cas = [
            (self.message(code='X' * 51), 'code trop long'),
            (self.message(min_equipiers=0), "nombre d'équipiers incohérent"),
            (self.message(min_equipiers=5, max_equipiers=4), "nombre d'équipiers incohérent"),
            (self.message(min_age=-1), 'âge minimum négatif'),
            ({**self.message(), 'email_invitation': ''}, 'adresse e-mail'),
            ({**self.message(), 'date_fermeture_inscriptions': '2026-06-02'},
             'doit précéder'),
            ({**self.message(), 'categories': []}, 'au moins une catégorie'),
        ]
        for message, attendu in cas:
            with self.subTest(attendu=attendu):
                erreurs = meetnroll.valider_message(message)
                self.assertEqual(len(erreurs), 1)
                self.assertIn(attendu, erreurs[0])
        double = self.message()
        double['categories'] = double['categories'] * 2
        self.assertIn('en double', meetnroll.valider_message(double)[0])


@ACTIVE
@mock.patch('inscriptions.meetnroll.requests.request')
class SynchronisationTest(Donnees):
    def setUp(self):
        super().setUp()
        CategorieFactory(course=self.edition, code='MIX')

    def test_creation_enregistre_uid(self, request):
        request.return_value = creee()
        resultat = meetnroll.synchroniser_course(self.edition, self.user)
        methode, url = request.call_args.args
        self.assertEqual(methode, 'PUT')
        self.assertEqual(url, 'https://meet.test/api/v1/integration/courses/6hdp/2026')
        self.assertEqual(request.call_args.kwargs['headers']['Authorization'], 'Bearer cle-test')
        self.assertEqual(request.call_args.kwargs['json']['categories'][0]['code'], 'MIX')
        self.assertTrue(resultat['creee'])
        self.assertEqual(Edition.objects.get(pk=self.edition.pk).meetnroll_uid, '6hdp-2026')
        self.assertEqual(meetnroll.url_gestion(self.edition),
                         'https://meet.test/mes-courses/6hdp-2026')
        self.assertEqual(meetnroll.url_publique(self.edition),
                         'https://meet.test/courses/6hdp-2026')

    def test_mise_a_jour_uid_deduit_de_l_url(self, request):
        request.return_value = reponse(200, {'url': 'https://meet.test/courses/renommee',
                                             'statut': 'mise_a_jour',
                                             'categories_orphelines': ['FEM']})
        resultat = meetnroll.synchroniser_course(self.edition, self.user)
        self.assertFalse(resultat['creee'])
        self.assertEqual(resultat['orphelines'], ['FEM'])
        self.assertEqual(Edition.objects.get(pk=self.edition.pk).meetnroll_uid, 'renommee')

    def test_validation_prealable_sans_appel(self, request):
        self.user.email = ''
        with self.assertRaises(meetnroll.ErreurMeetnroll) as contexte:
            meetnroll.synchroniser_course(self.edition, self.user)
        self.assertIn('adresse e-mail', contexte.exception.details[0])
        request.assert_not_called()

    def test_erreurs(self, request):
        cas = [
            (reponse(400, {'erreur': 'validation', 'detail': {
                'date_fermeture_inscriptions': ['Trop tard.'],
                'categories.MIX.min_equipiers': ['Au moins un.'],
                '__all__': ['Global.']}}),
             'refusé les données', ['Date de fermeture des inscriptions : Trop tard.',
                                    "Catégorie MIX : nombre minimum d'équipiers : Au moins un.",
                                    'Global.']),
            (reponse(401, {'erreur': 'cle_invalide'}), 'clé', []),
            (reponse(404, None, json_invalide=True), "pas activée côté Meet and Roll", []),
            (reponse(422, {'detail': [{'loc': ['body', 'donnees', 'nom'], 'msg': 'Requis'}]}),
             'format', ['donnees.nom : Requis']),
            (reponse(429, {'erreur': 'limite_atteinte'}), 'dans une minute', []),
            (reponse(502, None, json_invalide=True), 'code 502', []),
            (reponse(200, None, json_invalide=True), 'Réponse inattendue', []),
        ]
        for retour, message, details in cas:
            with self.subTest(statut=retour.status_code):
                request.return_value = retour
                with self.assertRaises(meetnroll.ErreurMeetnroll) as contexte:
                    meetnroll.synchroniser_course(self.edition, self.user)
                self.assertIn(message, contexte.exception.message)
                self.assertEqual(contexte.exception.details, details)
        self.assertEqual(Edition.objects.get(pk=self.edition.pk).meetnroll_uid, '')

    def test_reseau(self, request):
        for exception, message in ((requests.Timeout(), 'pas répondu à temps'),
                                   (requests.ConnectionError(), 'injoignable')):
            with self.subTest(message=message):
                request.side_effect = exception
                with self.assertRaises(meetnroll.ErreurMeetnroll) as contexte:
                    meetnroll.synchroniser_course(self.edition, self.user)
                self.assertIn(message, contexte.exception.message)


@mock.patch('inscriptions.meetnroll.requests.request')
class VueTest(Donnees):
    def setUp(self):
        super().setUp()
        Accreditation.objects.create(user=self.user, course=self.course, role='admin')
        self.client.force_login(self.user)
        self.client.cookies['course_uid'] = self.edition.key
        self.client.cookies['course_id'] = str(self.edition.id)
        self.page = '/course/'
        self.mix = CategorieFactory(course=self.edition, code='MIX')
        self.fem = CategorieFactory(course=self.edition, code='FEM')

    def envoyer(self, *categories):
        """POST de l'etape de selection ; toutes les categories par defaut."""
        categories = categories or (self.mix, self.fem)
        return self.client.post(VUE, {'categories': [c.id for c in categories]})

    def envoyees(self, request):
        return [c['code'] for c in request.call_args.kwargs['json']['categories']]

    def messages(self, reponse):
        return [(m.level_tag, str(m)) for m in get_messages(reponse.wsgi_request)]

    def test_integration_inactive(self, request):
        self.assertEqual(self.envoyer().status_code, 404)
        self.assertEqual(self.client.get(VUE).status_code, 404)
        page = self.client.get(self.page)
        self.assertNotContains(page, 'Meet and Roll')
        request.assert_not_called()

    @ACTIVE
    def test_page_de_selection(self, request):
        Categorie.objects.filter(pk=self.fem.pk).update(meetnroll=False)
        page = self.client.get(VUE)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Ouvrir une bourse aux équipiers')
        self.assertContains(page, 'Créer la bourse Meet and Roll')
        self.assertContains(page, 'value="%d" id="categorie-%d" checked' % (self.mix.id, self.mix.id))
        self.assertContains(page, 'value="%d" id="categorie-%d">' % (self.fem.id, self.fem.id))
        Edition.objects.filter(pk=self.edition.pk).update(meetnroll_uid='6hdp-2026')
        page = self.client.get(VUE)
        self.assertContains(page, 'Mettre à jour la bourse Meet and Roll')
        self.assertContains(page, 'est retirée de la bourse')
        self.assertContains(page, 'href="https://meet.test/mes-courses/6hdp-2026"')
        request.assert_not_called()

    @ACTIVE
    def test_selection_partielle_memorisee(self, request):
        request.return_value = creee()
        reponse_post = self.envoyer(self.fem)
        self.assertRedirects(reponse_post, self.page, fetch_redirect_response=False)
        self.assertEqual(self.envoyees(request), ['FEM'])
        self.assertEqual(list(self.edition.categories.filter(meetnroll=True)), [self.fem])
        request.return_value = reponse(200, {'uid': '6hdp-2026', 'url': 'https://meet.test/courses/6hdp-2026',
                                             'statut': 'mise_a_jour', 'categories_orphelines': []})
        self.envoyer(self.mix, self.fem)
        self.assertEqual(self.envoyees(request), ['MIX', 'FEM'])

    @ACTIVE
    def test_aucune_categorie_choisie(self, request):
        autre = CategorieFactory(code='AUTRE')  # categorie d'une autre edition : ignoree
        reponse_post = self.client.post(VUE, {'categories': [autre.id, 'x']})
        self.assertRedirects(reponse_post, VUE, fetch_redirect_response=False)
        self.assertIn('au moins une catégorie', self.messages(reponse_post)[0][1])
        self.assertEqual(self.edition.categories.filter(meetnroll=False).count(), 0)
        request.assert_not_called()

    @ACTIVE
    def test_accreditation_sans_role(self, request):
        Accreditation.objects.filter(user=self.user).update(role='')
        reponse = self.envoyer()
        self.assertEqual(reponse.status_code, 302)
        self.assertIn('login', reponse['Location'])
        request.assert_not_called()

    @ACTIVE
    def test_creation_par_un_organisateur(self, request):
        request.return_value = creee(statut='invitation_envoyee', uid='6hdp-2026')
        reponse = self.envoyer()
        self.assertRedirects(reponse, self.page, fetch_redirect_response=False)
        messages = self.messages(reponse)
        self.assertEqual(messages[0][0], 'success')
        self.assertIn("invitation a été envoyé à orga@example.com", messages[0][1])
        self.assertIn('https://meet.test/mes-courses/6hdp-2026', messages[0][1])
        self.assertTrue(any('publier' in texte for _niveau, texte in messages))
        self.assertEqual(Edition.objects.get(pk=self.edition.pk).meetnroll_uid, '6hdp-2026')

    @ACTIVE
    def test_creation_course_non_activee(self, request):
        self.course.active = False
        self.course.save()
        request.return_value = creee()
        messages = self.messages(self.envoyer())
        self.assertIn('Vous en êtes propriétaire', messages[0][1])
        self.assertTrue(any("validation par l'administrateur" in t for _n, t in messages))

    @ACTIVE
    def test_mise_a_jour_avec_orphelines(self, request):
        request.return_value = reponse(200, {'uid': 'x', 'url': 'https://meet.test/courses/x',
                                             'statut': 'mise_a_jour',
                                             'categories_orphelines': ['FEM', 'VET']})
        messages = self.messages(self.envoyer())
        self.assertIn('mise à jour', messages[0][1])
        self.assertIn(('warning', 'Catégories conservées sur Meet and Roll car utilisées par '
                                  'des annonces : FEM, VET.'), messages)
        self.assertFalse(any('publier' in t for _n, t in messages))

    @ACTIVE
    def test_erreur_affichee(self, request):
        request.return_value = reponse(400, {'erreur': 'validation',
                                             'detail': {'nom': ['<b>Trop long</b>']}})
        reponse_post = self.envoyer()
        self.assertRedirects(reponse_post, VUE, fetch_redirect_response=False)
        messages = self.messages(reponse_post)
        self.assertEqual(messages[0][0], 'error')
        self.assertIn('<li>Nom : &lt;b&gt;Trop long&lt;/b&gt;</li>', messages[0][1])

    @ACTIVE
    def test_superuser(self, request):
        racine = User.objects.create_superuser('root', 'root@example.com', 'pass1234')
        self.client.force_login(racine)
        request.return_value = creee()
        self.envoyer()
        self.assertEqual(request.call_args.kwargs['json']['email_invitation'], 'root@example.com')

    @ACTIVE
    def test_edition_passee(self, request):
        self.edition.date = date.today() - timedelta(days=1)
        self.edition.date_fermeture = self.edition.date
        self.edition.save()
        messages = self.messages(self.envoyer())
        self.assertIn('passée', messages[0][1])
        reponse_get = self.client.get(VUE)
        self.assertRedirects(reponse_get, self.page, fetch_redirect_response=False)
        request.assert_not_called()

    @ACTIVE
    def test_boutons_du_tableau_de_bord(self, request):
        page = self.client.get(self.page)
        self.assertContains(page, 'Ouvrir une bourse aux équipiers (Meet and Roll)')
        self.assertContains(page, 'href="%s"' % VUE)
        self.assertNotContains(page, 'Voir sur Meet and Roll')
        Edition.objects.filter(pk=self.edition.pk).update(meetnroll_uid='6hdp-2026')
        page = self.client.get(self.page)
        self.assertContains(page, 'Mettre à jour la bourse Meet and Roll')
        self.assertContains(page, 'href="https://meet.test/mes-courses/6hdp-2026"')
        Edition.objects.filter(pk=self.edition.pk).update(
            date=date.today() - timedelta(days=1), date_fermeture=date.today() - timedelta(days=2))
        page = self.client.get(self.page)
        self.assertNotContains(page, 'Mettre à jour la bourse Meet and Roll')
        self.assertContains(page, 'Voir sur Meet and Roll')

    @ACTIVE
    def test_plus_de_bouton_dans_l_edition(self, request):
        Edition.objects.filter(pk=self.edition.pk).update(meetnroll_uid='6hdp-2026')
        page = self.client.get('/course/inscriptions/edition/%d/change/' % self.edition.pk)
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'Meet and Roll')


class NouvelleEditionTest(BaseTestCase):
    def test_uid_meetnroll_non_repris(self):
        self.assertNotIn('meetnroll_uid', EditionForm.base_fields)
        self.assertNotIn('meetnroll_uid', EditionForm.REPRISE)
