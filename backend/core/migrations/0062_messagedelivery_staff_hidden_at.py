from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('core', '0061_support_reply_notice')]

    operations = [
        migrations.AddField(
            model_name='messagedelivery',
            name='staff_hidden_at',
            field=models.DateTimeField(blank=True, editable=False, null=True),
        ),
    ]
