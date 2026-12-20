from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('inscriptions', '0106_create_missing_accounts'),
    ]

    operations = [
        migrations.AddField(
            model_name='edition',
            name='meetnroll_uid',
            field=models.CharField(blank=True, default='', editable=False, help_text="Course Meet and Roll (bourse aux équipiers) liée à cette édition, renseignée par le bouton de l'admin.", max_length=100, verbose_name='uid Meet and Roll'),
        ),
    ]
