from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('inscriptions', '0107_edition_meetnroll_uid'),
    ]

    operations = [
        migrations.AddField(
            model_name='categorie',
            name='meetnroll',
            field=models.BooleanField(default=True, editable=False, help_text="Catégorie proposée dans la bourse aux équipiers Meet and Roll, choisie à l'étape de sélection avant chaque envoi (vue /course/meetnroll/).", verbose_name='Envoyée à Meet and Roll'),
        ),
    ]
