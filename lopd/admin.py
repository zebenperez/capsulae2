from django.contrib import admin
from django.utils.html import format_html
from .models import *


class LOPDTemplateAdmin(admin.ModelAdmin):
    list_display = ('name', 'company')
    readonly_fields = ('preview',)
    fields = ('name', 'company', 'temp', 'preview')

    def preview(self, obj):
        if not obj or not obj.temp:
            return 'Guarda una plantilla con contenido para ver su resultado.'

        # El iframe evita que los estilos de la plantilla modifiquen el admin.
        document = '<!doctype html><html><head><meta charset="utf-8"></head><body>{}</body></html>'.format(obj.temp)
        return format_html(
            '<iframe title="Vista previa de la plantilla" srcdoc="{}" '
            'style="width: 100%; min-height: 600px; border: 1px solid #ccc; background: #fff;"></iframe>',
            document,
        )

    preview.short_description = 'Vista previa'

admin.site.register(LOPDConsents)
admin.site.register(LOPDTemplate, LOPDTemplateAdmin)
