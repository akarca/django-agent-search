from django.contrib import admin

from .models import Page


@admin.register(Page)
class PageAdmin(admin.ModelAdmin):
    list_display = ("url", "title", "lang", "indexed", "status", "fetched_at", "skipped")
    list_filter = ("indexed", "lang", "status")
    search_fields = ("url", "title")
    readonly_fields = [f.name for f in Page._meta.fields]

    def has_add_permission(self, request):
        return False
