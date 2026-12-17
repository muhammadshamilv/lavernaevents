"""Django /admin/ helpers."""

from django.contrib import messages

NO_DELETE_NOTE = (
    "Deleting is turned off here because it would leave the stored files behind. "
    "Use the admin panel in the web app (Users, Templates, Media) or the organizer's own pages."
)


class NoDeleteAdminMixin:
    """Turn off delete (the button, the delete page and the bulk "delete
    selected" action) for a model whose rows own stored files: Django's admin
    deletes rows but never their files. The admin panel and the organizer's
    pages go through the services that remove the files after the commit."""

    def has_delete_permission(self, request, obj=None):
        return False

    def changelist_view(self, request, extra_context=None):
        if request.method == "GET":
            messages.info(request, NO_DELETE_NOTE)

        return super().changelist_view(request, extra_context)
