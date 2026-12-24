import django.db.models.deletion
import django.db.models.functions.math
import django.db.models.lookups
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
    ]

    operations = [
        migrations.CreateModel(
            name='Contact',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('wa_id', models.CharField(max_length=32, unique=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
            ],
        ),
        migrations.CreateModel(
            name='Resource',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=100)),
            ],
        ),
        migrations.CreateModel(
            name='Service',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=100)),
                ('active', models.BooleanField(default=True)),
            ],
        ),
        migrations.CreateModel(
            name='Slot',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('starts_at', models.DateTimeField()),
                ('resource', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='bot.resource')),
            ],
        ),
        migrations.CreateModel(
            name='Booking',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('contact', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='bot.contact')),
                ('service', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='bot.service')),
                ('slot', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, to='bot.slot')),
            ],
        ),
        migrations.CreateModel(
            name='Conversation',
            fields=[
                ('contact', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, primary_key=True, serialize=False, to='bot.contact')),
                ('step', models.CharField(choices=[('choosing_service', 'Choosing Service'), ('choosing_slot', 'Choosing Slot'), ('confirming', 'Confirming')], max_length=16)),
                ('token', models.CharField(max_length=64)),
                ('expires_at', models.DateTimeField()),
                ('service', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to='bot.service')),
                ('slot', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, to='bot.slot')),
            ],
        ),
        migrations.CreateModel(
            name='InboundMessage',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('message_id', models.CharField(max_length=255, unique=True)),
                ('kind', models.CharField(choices=[('text', 'Text'), ('selection', 'Selection'), ('unsupported', 'Unsupported')], max_length=11)),
                ('selection_id', models.CharField(blank=True, max_length=255)),
                ('received_at', models.DateTimeField()),
                ('status', models.CharField(choices=[('pending', 'Pending'), ('processed', 'Processed'), ('failed', 'Failed')], default='pending', max_length=9)),
                ('attempts', models.PositiveIntegerField(default=0)),
                ('processed_at', models.DateTimeField(blank=True, null=True)),
                ('error', models.CharField(blank=True, choices=[('processing_failed', 'Processing Failed')], max_length=32)),
                ('contact', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='bot.contact')),
            ],
            options={
                'indexes': [models.Index(condition=models.Q(('status', 'pending')), fields=['contact', 'received_at', 'id'], name='inbound_pending_contact_idx')],
                'constraints': [models.CheckConstraint(condition=models.Q(('kind__in', ['text', 'selection', 'unsupported'])), name='inbound_kind_valid'), models.CheckConstraint(condition=models.Q(('kind', 'selection'), ('selection_id', ''), _connector='OR'), name='inbound_selection_id_matches_kind'), models.CheckConstraint(condition=models.Q(('status__in', ['pending', 'processed', 'failed'])), name='inbound_status_valid'), models.CheckConstraint(condition=models.Q(('error__in', ['', 'processing_failed'])), name='inbound_error_valid')],
            },
        ),
        migrations.CreateModel(
            name='OutboundMessage',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('logical_key', models.CharField(max_length=255, unique=True)),
                ('payload', models.JSONField()),
                ('status', models.CharField(choices=[('pending', 'Pending'), ('sending', 'Sending'), ('sent', 'Sent'), ('uncertain', 'Uncertain'), ('failed', 'Failed')], default='pending', max_length=9)),
                ('attempts', models.PositiveIntegerField(default=0)),
                ('next_attempt_at', models.DateTimeField()),
                ('claim_token', models.UUIDField(blank=True, null=True)),
                ('lease_until', models.DateTimeField(blank=True, null=True)),
                ('provider_message_id', models.CharField(blank=True, max_length=255)),
                ('error', models.CharField(blank=True, choices=[('rate_limited', 'Rate Limited'), ('connection_not_opened', 'Connection Not Opened'), ('provider_rejected', 'Provider Rejected'), ('provider_unavailable', 'Provider Unavailable'), ('send_timeout', 'Send Timeout'), ('connection_lost', 'Connection Lost'), ('invalid_provider_response', 'Invalid Provider Response'), ('lease_expired', 'Lease Expired')], max_length=32)),
                ('contact', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='bot.contact')),
            ],
            options={
                'indexes': [models.Index(condition=models.Q(('status', 'pending')), fields=['contact', 'id'], name='outbound_pending_contact_idx')],
                'constraints': [models.CheckConstraint(condition=models.Q(('status__in', ['pending', 'sending', 'sent', 'uncertain', 'failed'])), name='outbound_status_valid'), models.CheckConstraint(condition=models.Q(('error__in', ['', 'rate_limited', 'connection_not_opened', 'provider_rejected', 'provider_unavailable', 'send_timeout', 'connection_lost', 'invalid_provider_response', 'lease_expired'])), name='outbound_error_valid'), models.CheckConstraint(condition=models.Q(models.Q(('status', 'sending'), _negated=True), models.Q(('claim_token__isnull', False), ('lease_until__isnull', False)), _connector='OR'), name='outbound_sending_requires_claim'), models.UniqueConstraint(condition=models.Q(('status', 'sending')), fields=('contact',), name='outbound_one_sending_per_contact')],
            },
        ),
        migrations.AddConstraint(
            model_name='slot',
            constraint=models.UniqueConstraint(fields=('starts_at', 'resource'), name='slot_resource_start_uq'),
        ),
        migrations.AddConstraint(
            model_name='slot',
            constraint=models.CheckConstraint(condition=django.db.models.lookups.Exact(django.db.models.functions.math.Mod(models.Func(models.F('starts_at'), output_field=models.DecimalField(), template='EXTRACT(EPOCH FROM %(expressions)s)'), models.Value(1800)), models.Value(0)), name='slot_starts_at_half_hour'),
        ),
        migrations.AddConstraint(
            model_name='booking',
            constraint=models.UniqueConstraint(fields=('slot',), name='booking_slot_unique'),
        ),
        migrations.AddConstraint(
            model_name='conversation',
            constraint=models.CheckConstraint(condition=models.Q(('step__in', ['choosing_service', 'choosing_slot', 'confirming'])), name='conversation_step_valid'),
        ),
    ]
