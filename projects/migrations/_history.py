"""Equivalences with the four grouped migrations deployed before the histories met."""
from django.db import migrations
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.recorder import MigrationRecorder


class ProductionEquivalent(migrations.Migration):
    def already_applied_in_production_history(self, schema_editor):
        return MigrationRecorder(schema_editor.connection).migration_qs.filter(
            app=self.app_label, name=self.production_equivalent,
        ).exists()

    def apply(self, project_state, schema_editor, collect_sql=False):
        if self.already_applied_in_production_history(schema_editor):
            # The deployed migration already performed this group of operations.
            # Let Django record this equivalent step and advance its historical models.
            return self.mutate_state(project_state, preserve=False)
        return super().apply(project_state, schema_editor, collect_sql)

    def unapply(self, project_state, schema_editor, collect_sql=False):
        if self.already_applied_in_production_history(schema_editor):
            raise IrreversibleError(
                "Cannot reverse %s independently of the recorded migration %s."
                % (self.name, self.production_equivalent)
            )
        return super().unapply(project_state, schema_editor, collect_sql)
