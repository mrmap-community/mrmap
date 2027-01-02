"""The people, their organizations and their roles (#1849).

The tables of the accounts app as its models declare them today: the users
with their addresses and contacts, the organizations and groups, the role
catalogue with its audit rows, the dedicated guardian tables of the object
permissions, and the ledger of the retired legacy groups. The chain was
rebuilt from the present models for the 0.x reset of ADR-0002 §5; the
statements which only ever moved an existing database forward - the rows
moving out of guardian's shared table, the columns turning NOT NULL, the
legacy groups being retired - have no row to act on here. The roles and the
anonymous viewer which an instance is expected to hold are seeded by the
migrations which follow.
"""

import accounts.managers.users
import accounts.models.users
import django.contrib.auth.models
import django.contrib.auth.tokens
import django.contrib.auth.validators
import django.db.models.deletion
import django.utils.timezone
import extras.models
import simple_history.models
import uuid
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ('auth', '0012_alter_user_first_name_max_length'),
    ]

    operations = [
        migrations.CreateModel(
            name='Organization',
            fields=[
                ('group_ptr', models.OneToOneField(auto_created=True, on_delete=django.db.models.deletion.CASCADE, parent_link=True, primary_key=True, serialize=False, to='auth.group')),
                ('person_name', models.CharField(blank=True, default='', max_length=200, verbose_name='Contact person')),
                ('email', models.EmailField(blank=True, default='', max_length=100, verbose_name='E-Mail')),
                ('phone', models.CharField(blank=True, default='', max_length=100, verbose_name='Phone')),
                ('facsimile', models.CharField(blank=True, default='', max_length=100, verbose_name='Facsimile')),
                ('city', models.CharField(blank=True, default='', max_length=100, verbose_name='City')),
                ('postal_code', models.CharField(blank=True, default='', max_length=100, verbose_name='Postal code')),
                ('address_type', models.CharField(blank=True, default='', max_length=100, verbose_name='Address type')),
                ('address', models.CharField(blank=True, default='', max_length=100, verbose_name='Address')),
                ('state_or_province', models.CharField(blank=True, default='', max_length=100, verbose_name='State or province')),
                ('country', models.CharField(blank=True, default='', max_length=100, verbose_name='Country')),
                ('description', models.TextField(blank=True, default='', help_text='Describe what this organization representing', verbose_name='description')),
            ],
            options={
                'verbose_name': 'Organization',
                'verbose_name_plural': 'Organizations',
                'ordering': ['name'],
                'permissions': [('can_publish_for_organization', 'Can publish for this organization')],
            },
            bases=('auth.group', models.Model),
            managers=[
                ('objects', django.contrib.auth.models.GroupManager()),
            ],
        ),
        migrations.CreateModel(
            name='User',
            fields=[
                ('password', models.CharField(max_length=128, verbose_name='password')),
                ('last_login', models.DateTimeField(blank=True, null=True, verbose_name='last login')),
                ('is_superuser', models.BooleanField(default=False, help_text='Designates that this user has all permissions without explicitly assigning them.', verbose_name='superuser status')),
                ('username', models.CharField(error_messages={'unique': 'A user with that username already exists.'}, help_text='Required. 150 characters or fewer. Letters, digits and @/./+/-/_ only.', max_length=150, unique=True, validators=[django.contrib.auth.validators.UnicodeUsernameValidator()], verbose_name='username')),
                ('first_name', models.CharField(blank=True, max_length=150, verbose_name='first name')),
                ('last_name', models.CharField(blank=True, max_length=150, verbose_name='last name')),
                ('email', models.EmailField(blank=True, max_length=254, verbose_name='email address')),
                ('is_staff', models.BooleanField(default=False, help_text='Designates whether the user can log into this admin site.', verbose_name='staff status')),
                ('is_active', models.BooleanField(default=True, help_text='Designates whether this user should be treated as active. Unselect this instead of deleting accounts.', verbose_name='active')),
                ('date_joined', models.DateTimeField(default=django.utils.timezone.now, verbose_name='date joined')),
                ('id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('confirmed_newsletter', models.BooleanField(default=False, verbose_name='I want to sign up for the newsletter')),
                ('confirmed_survey', models.BooleanField(default=False, verbose_name='I want to participate in surveys')),
                ('confirmed_dsgvo', models.DateTimeField(auto_now_add=True, help_text='I understand and accept that my data will be automatically processed and securely stored, as it is stated in the general data protection regulation (GDPR).')),
                ('settings', models.JSONField(default=accounts.models.users.get_settings_default, help_text='json storage on backend to provide configurations for frontends.', verbose_name='settings')),
                ('groups', models.ManyToManyField(blank=True, help_text='The groups this user belongs to. A user will get all permissions granted to each of their groups.', related_name='user_set', related_query_name='user', to='auth.group', verbose_name='groups')),
                ('user_permissions', models.ManyToManyField(blank=True, help_text='Specific permissions for this user.', related_name='user_set', related_query_name='user', to='auth.permission', verbose_name='user permissions')),
            ],
            options={
                'verbose_name': 'User',
                'verbose_name_plural': 'Users',
            },
            managers=[
                ('objects', accounts.managers.users.CustomUserManager()),
            ],
        ),
        migrations.CreateModel(
            name='HistoricalRoleDefinition',
            fields=[
                ('id', models.BigIntegerField(auto_created=True, blank=True, db_index=True, verbose_name='ID')),
                ('slug', models.SlugField(help_text="the machine name of the role, such as 'resource_editor'; code and later issues refer to a role by this name", max_length=100, verbose_name='slug')),
                ('label', models.CharField(help_text='the display name of the role', max_length=200, verbose_name='label')),
                ('description', models.TextField(blank=True, default='', help_text='what the role is for, for the operator reading the role list', verbose_name='description')),
                ('scope', models.CharField(choices=[('PLATFORM', 'Platform'), ('ORGANIZATION', 'Organization')], default='ORGANIZATION', help_text='PLATFORM for roles which reach over all organizations, ORGANIZATION for the roles a member of one organization gets', max_length=20, verbose_name='scope')),
                ('is_builtin', models.BooleanField(default=False, editable=False, help_text='shipped with MrMap: the row is seeded by migration, kept by manage.py sync_role_definitions and cannot be deleted', verbose_name='is builtin')),
                ('is_default', models.BooleanField(default=False, help_text='membership grants this role automatically, once #732 applies roles to memberships', verbose_name='is default')),
                ('is_assignable', models.BooleanField(default=True, help_text='the role is offered in the member picker; platform_admin is not, because holding it is not an ordinary membership', verbose_name='is assignable')),
                ('history_id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('history_date', models.DateTimeField(db_index=True)),
                ('history_change_reason', models.CharField(max_length=100, null=True)),
                ('history_type', models.CharField(choices=[('+', 'Created'), ('~', 'Changed'), ('-', 'Deleted')], max_length=1)),
                ('history_user', models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'verbose_name': 'historical role definition',
                'verbose_name_plural': 'historical role definitions',
                'ordering': ('-history_date', '-history_id'),
                'get_latest_by': ('history_date', 'history_id'),
            },
            bases=(simple_history.models.HistoricalChanges, models.Model),
        ),
        migrations.CreateModel(
            name='RoleDefinition',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('slug', models.SlugField(help_text="the machine name of the role, such as 'resource_editor'; code and later issues refer to a role by this name", max_length=100, unique=True, verbose_name='slug')),
                ('label', models.CharField(help_text='the display name of the role', max_length=200, verbose_name='label')),
                ('description', models.TextField(blank=True, default='', help_text='what the role is for, for the operator reading the role list', verbose_name='description')),
                ('scope', models.CharField(choices=[('PLATFORM', 'Platform'), ('ORGANIZATION', 'Organization')], default='ORGANIZATION', help_text='PLATFORM for roles which reach over all organizations, ORGANIZATION for the roles a member of one organization gets', max_length=20, verbose_name='scope')),
                ('is_builtin', models.BooleanField(default=False, editable=False, help_text='shipped with MrMap: the row is seeded by migration, kept by manage.py sync_role_definitions and cannot be deleted', verbose_name='is builtin')),
                ('is_default', models.BooleanField(default=False, help_text='membership grants this role automatically, once #732 applies roles to memberships', verbose_name='is default')),
                ('is_assignable', models.BooleanField(default=True, help_text='the role is offered in the member picker; platform_admin is not, because holding it is not an ordinary membership', verbose_name='is assignable')),
                ('permissions', models.ManyToManyField(blank=True, help_text='the global permissions which make up the role; object grants stay the work of django-guardian', related_name='role_definitions', to='auth.permission', verbose_name='permissions')),
            ],
            options={
                'verbose_name': 'role definition',
                'verbose_name_plural': 'role definitions',
                'ordering': ['slug'],
                'permissions': [('grant_platform_role', 'Can grant a platform scoped role')],
            },
            bases=(extras.models.HistoricalRecordMixin, models.Model),
        ),
        migrations.CreateModel(
            name='Role',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('is_active', models.BooleanField(default=True, help_text='false for a legacy group which is retired by #741; a retired role grants through its group until it is gone, but takes no new membership', verbose_name='is active')),
                ('created_at', models.DateTimeField(default=django.utils.timezone.now, editable=False, verbose_name='created at')),
                ('created_by', models.ForeignKey(blank=True, help_text='who created this role; empty when a migration or the bootstrap of a new organization created it', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='created_roles', to=settings.AUTH_USER_MODEL, verbose_name='created by')),
                ('group', models.OneToOneField(help_text='the group whose members hold this role; django-guardian and Django resolve its permissions, so nothing else enforces a role', on_delete=django.db.models.deletion.PROTECT, related_name='role', to='auth.group', verbose_name='group')),
                ('organization', models.ForeignKey(blank=True, help_text='the organization this role belongs to; empty only for a role of PLATFORM scope, which reaches over all organizations', null=True, on_delete=django.db.models.deletion.CASCADE, related_name='roles', to='accounts.organization', verbose_name='organization')),
                ('role_definition', models.ForeignKey(help_text='what this role means, from the catalogue of #731', on_delete=django.db.models.deletion.PROTECT, related_name='roles', to='accounts.roledefinition', verbose_name='role definition')),
            ],
            options={
                'verbose_name': 'role',
                'verbose_name_plural': 'roles',
                'ordering': ['organization__name', 'role_definition__slug'],
            },
        ),
        migrations.CreateModel(
            name='LegacyGroupRetirement',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('group_pk', models.BigIntegerField(help_text='the primary key the retired auth.Group row had; the row is gone, this names it', unique=True, verbose_name='group pk')),
                ('group_name', models.CharField(help_text='the name the retired group carried, for reading', max_length=150, verbose_name='group name')),
                ('members', models.JSONField(default=list, help_text='the usernames which held the retired group, and where each of them went: adopted into the successor role, or already holding it', verbose_name='members')),
                ('grants', models.JSONField(default=list, help_text='the backup of every guardian grant row deleted with the group: its model, object, permission and the disposition it was reconciled to', verbose_name='grants')),
                ('grants_covered', models.PositiveIntegerField(default=0, editable=False, help_text='how many of those rows the successor role already granted through the facade of #734', verbose_name='grants covered')),
                ('grants_preserved', models.PositiveIntegerField(default=0, editable=False, help_text='how many of those rows were written onto the members who already held them, because no role grants them', verbose_name='grants preserved')),
                ('retired_at', models.DateTimeField(default=django.utils.timezone.now, editable=False, verbose_name='retired at')),
                ('organization', models.ForeignKey(blank=True, help_text='the organization the retired role belonged to', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='retirements', to='accounts.organization', verbose_name='organization')),
                ('successor', models.ForeignKey(blank=True, help_text="the active role whose members took the retired group's members and reconciled grants", null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='retired_group_records', to='accounts.role', verbose_name='successor role')),
                ('role_definition', models.ForeignKey(blank=True, help_text='what the retired role meant, from the catalogue', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='retirements', to='accounts.roledefinition', verbose_name='role definition')),
            ],
            options={
                'verbose_name': 'legacy group retirement',
                'verbose_name_plural': 'legacy group retirements',
                'ordering': ['group_pk'],
            },
        ),
        migrations.CreateModel(
            name='HistoricalRoleDefinition_permissions',
            fields=[
                ('id', models.BigIntegerField(auto_created=True, blank=True, db_index=True, verbose_name='ID')),
                ('m2m_history_id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('history', models.ForeignKey(db_constraint=False, on_delete=django.db.models.deletion.DO_NOTHING, to='accounts.historicalroledefinition')),
                ('permission', models.ForeignKey(blank=True, db_constraint=False, db_tablespace='', null=True, on_delete=django.db.models.deletion.DO_NOTHING, related_name='+', to='auth.permission')),
                ('roledefinition', models.ForeignKey(blank=True, db_constraint=False, db_tablespace='', null=True, on_delete=django.db.models.deletion.DO_NOTHING, related_name='+', to='accounts.roledefinition')),
            ],
            options={
                'verbose_name': 'HistoricalRoleDefinition_permissions',
            },
            bases=(simple_history.models.HistoricalChanges, models.Model),
        ),
        migrations.AddField(
            model_name='historicalroledefinition',
            name='history_relation',
            field=models.ForeignKey(db_constraint=False, on_delete=django.db.models.deletion.DO_NOTHING, related_name='change_logs', to='accounts.roledefinition'),
        ),
        migrations.CreateModel(
            name='HistoricalRole',
            fields=[
                ('id', models.BigIntegerField(auto_created=True, blank=True, db_index=True, verbose_name='ID')),
                ('is_active', models.BooleanField(default=True, help_text='false for a legacy group which is retired by #741; a retired role grants through its group until it is gone, but takes no new membership', verbose_name='is active')),
                ('created_at', models.DateTimeField(default=django.utils.timezone.now, editable=False, verbose_name='created at')),
                ('history_id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('history_date', models.DateTimeField(db_index=True)),
                ('history_change_reason', models.CharField(max_length=100, null=True)),
                ('history_type', models.CharField(choices=[('+', 'Created'), ('~', 'Changed'), ('-', 'Deleted')], max_length=1)),
                ('created_by', models.ForeignKey(blank=True, db_constraint=False, help_text='who created this role; empty when a migration or the bootstrap of a new organization created it', null=True, on_delete=django.db.models.deletion.DO_NOTHING, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='created by')),
                ('group', models.ForeignKey(blank=True, db_constraint=False, help_text='the group whose members hold this role; django-guardian and Django resolve its permissions, so nothing else enforces a role', null=True, on_delete=django.db.models.deletion.DO_NOTHING, related_name='+', to='auth.group', verbose_name='group')),
                ('history_user', models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL)),
                ('organization', models.ForeignKey(blank=True, db_constraint=False, help_text='the organization this role belongs to; empty only for a role of PLATFORM scope, which reaches over all organizations', null=True, on_delete=django.db.models.deletion.DO_NOTHING, related_name='+', to='accounts.organization', verbose_name='organization')),
                ('history_relation', models.ForeignKey(db_constraint=False, on_delete=django.db.models.deletion.DO_NOTHING, related_name='change_logs', to='accounts.role')),
                ('role_definition', models.ForeignKey(blank=True, db_constraint=False, help_text='what this role means, from the catalogue of #731', null=True, on_delete=django.db.models.deletion.DO_NOTHING, related_name='+', to='accounts.roledefinition', verbose_name='role definition')),
            ],
            options={
                'verbose_name': 'historical role',
                'verbose_name_plural': 'historical roles',
                'ordering': ('-history_date', '-history_id'),
                'get_latest_by': ('history_date', 'history_id'),
            },
            bases=(simple_history.models.HistoricalChanges, models.Model),
        ),
        migrations.CreateModel(
            name='RoleMembership',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('granted_at', models.DateTimeField(default=django.utils.timezone.now, editable=False, verbose_name='granted at')),
                ('valid_until', models.DateTimeField(blank=True, default=None, help_text='when the membership stops being valid; revoked by the periodic task of #741', null=True, verbose_name='valid until')),
                ('granted_by', models.ForeignKey(blank=True, help_text='who added the user to the role; empty for a membership a migration or a bootstrap took over, where no decision is known', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='granted_role_memberships', to=settings.AUTH_USER_MODEL, verbose_name='granted by')),
                ('role', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='memberships', to='accounts.role', verbose_name='role')),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='role_memberships', to=settings.AUTH_USER_MODEL, verbose_name='user')),
            ],
            options={
                'verbose_name': 'role membership',
                'verbose_name_plural': 'role memberships',
                'ordering': ['role', 'user'],
            },
            bases=(extras.models.HistoricalRecordMixin, models.Model),
        ),
        migrations.CreateModel(
            name='HistoricalRoleMembership',
            fields=[
                ('id', models.BigIntegerField(auto_created=True, blank=True, db_index=True, verbose_name='ID')),
                ('granted_at', models.DateTimeField(default=django.utils.timezone.now, editable=False, verbose_name='granted at')),
                ('valid_until', models.DateTimeField(blank=True, default=None, help_text='when the membership stops being valid; revoked by the periodic task of #741', null=True, verbose_name='valid until')),
                ('history_id', models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ('history_date', models.DateTimeField(db_index=True)),
                ('history_change_reason', models.CharField(max_length=100, null=True)),
                ('history_type', models.CharField(choices=[('+', 'Created'), ('~', 'Changed'), ('-', 'Deleted')], max_length=1)),
                ('granted_by', models.ForeignKey(blank=True, db_constraint=False, help_text='who added the user to the role; empty for a membership a migration or a bootstrap took over, where no decision is known', null=True, on_delete=django.db.models.deletion.DO_NOTHING, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='granted by')),
                ('history_user', models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL)),
                ('user', models.ForeignKey(blank=True, db_constraint=False, null=True, on_delete=django.db.models.deletion.DO_NOTHING, related_name='+', to=settings.AUTH_USER_MODEL, verbose_name='user')),
                ('role', models.ForeignKey(blank=True, db_constraint=False, null=True, on_delete=django.db.models.deletion.DO_NOTHING, related_name='+', to='accounts.role', verbose_name='role')),
                ('history_relation', models.ForeignKey(db_constraint=False, on_delete=django.db.models.deletion.DO_NOTHING, related_name='change_logs', to='accounts.rolemembership')),
            ],
            options={
                'verbose_name': 'historical role membership',
                'verbose_name_plural': 'historical role memberships',
                'ordering': ('-history_date', '-history_id'),
                'get_latest_by': ('history_date', 'history_id'),
            },
            bases=(simple_history.models.HistoricalChanges, models.Model),
        ),
        migrations.CreateModel(
            name='UserActivation',
            fields=[
                ('activation_until', models.DateTimeField()),
                ('activation_hash', models.CharField(max_length=500, primary_key=True, serialize=False)),
                ('user', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, to=settings.AUTH_USER_MODEL)),
            ],
            bases=(models.Model, django.contrib.auth.tokens.PasswordResetTokenGenerator),
        ),
        migrations.CreateModel(
            name='GroupGroupObjectPermission',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('content_object', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='granted_group_object_permissions', to='auth.group')),
                ('group', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='auth.group')),
                ('permission', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='auth.permission')),
            ],
            options={
                'abstract': False,
                'unique_together': {('group', 'permission', 'content_object')},
            },
        ),
        migrations.CreateModel(
            name='GroupUserObjectPermission',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('content_object', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='granted_user_object_permissions', to='auth.group')),
                ('permission', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='auth.permission')),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'abstract': False,
                'unique_together': {('user', 'permission', 'content_object')},
            },
        ),
        migrations.CreateModel(
            name='OrganizationGroupObjectPermission',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('created_at', models.DateTimeField(default=django.utils.timezone.now, editable=False, help_text='when this grant row was written', verbose_name='created at')),
                ('content_object', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='group_object_permissions', to='accounts.organization')),
                ('granted_by', models.ForeignKey(blank=True, help_text='the user who wrote this grant; empty for a grant the creation bootstrap or a migration wrote, where no person decided', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='%(class)s_granted_object_grants', to=settings.AUTH_USER_MODEL, verbose_name='granted by')),
                ('group', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='auth.group')),
                ('permission', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='auth.permission')),
            ],
            options={
                'abstract': False,
                'unique_together': {('group', 'permission', 'content_object')},
            },
        ),
        migrations.CreateModel(
            name='OrganizationUserObjectPermission',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('created_at', models.DateTimeField(default=django.utils.timezone.now, editable=False, help_text='when this grant row was written', verbose_name='created at')),
                ('content_object', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='user_object_permissions', to='accounts.organization')),
                ('granted_by', models.ForeignKey(blank=True, help_text='the user who wrote this grant; empty for a grant the creation bootstrap or a migration wrote, where no person decided', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='%(class)s_granted_object_grants', to=settings.AUTH_USER_MODEL, verbose_name='granted by')),
                ('permission', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to='auth.permission')),
                ('user', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'abstract': False,
                'unique_together': {('user', 'permission', 'content_object')},
            },
        ),
        migrations.CreateModel(
            name='PublishRequest',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('message', models.TextField(blank=True)),
                ('activation_until', models.DateTimeField(blank=True, null=True)),
                ('is_accepted', models.BooleanField(default=False, verbose_name='accepted')),
                ('from_organization', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='from_pending_publish_requests', to='accounts.organization', verbose_name='requesting organization')),
                ('to_organization', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='to_pending_publish_requests', to='accounts.organization', verbose_name='requested organization')),
            ],
            options={
                'verbose_name': 'Pending publish request',
                'verbose_name_plural': 'Pending publish requests',
                'constraints': [models.UniqueConstraint(fields=('from_organization', 'to_organization'), name='unique_publish_request_per_organization_pair')],
            },
        ),
        migrations.AddConstraint(
            model_name='role',
            constraint=models.UniqueConstraint(condition=models.Q(('is_active', True)), fields=('role_definition', 'organization'), name='unique_active_role_per_definition_and_org', nulls_distinct=False),
        ),
        migrations.AddConstraint(
            model_name='rolemembership',
            constraint=models.UniqueConstraint(fields=('role', 'user'), name='unique_membership_per_role_and_user'),
        ),
    ]
