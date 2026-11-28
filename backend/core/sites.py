"""Site de rattachement d'un utilisateur (decision du proprietaire, 2026-11-28).

Un utilisateur rattache a un site (tenants.User.site) ne voit et ne saisit que pour son site, partout SAUF en
tracabilite et en rappel, qui restent sur toute l'entreprise (un lot passe d'une usine a l'autre, un rappel doit
le suivre). Un utilisateur sans site voit toute l'entreprise.

La RLS isole toujours les entreprises. Ce filtre-ci s'ajoute a l'interieur d'une entreprise : il n'est pas une
barriere de la base, donc chaque lecture et chaque saisie d'un ecran metier doit passer par ces fonctions.
"""

from django.http import Http404
from rest_framework.exceptions import ValidationError


def locked_site_id(user):
    """Site impose a l'utilisateur, ou None (toute l'entreprise)."""
    return getattr(user, "site_id", None) if user is not None else None


def on_user_site(queryset, user, field="site_id"):
    """Limite une lecture au site de l'utilisateur rattache. `field` : chemin vers le site."""
    site_id = locked_site_id(user)
    return queryset.filter(**{field: site_id}) if site_id else queryset


def check_user_site(user, site_id):
    """Objet d'un autre site : introuvable (404) pour un utilisateur rattache, comme un objet d'un autre client."""
    locked = locked_site_id(user)
    if locked and site_id != locked:
        raise Http404


def entry_site(user, site):
    """Site d'une saisie : celui de l'utilisateur rattache. Un autre site est refuse."""
    locked = locked_site_id(user)
    if not locked:
        return site
    if site is not None and site.id != locked:
        raise ValidationError({"site": [f"Vous êtes rattaché au site {user.site.name} : "
                                        "pas de saisie pour un autre site."]})
    return user.site


def user_sites(user):
    """Sites proposes dans les listes : le sien pour un utilisateur rattache, sinon tous."""
    from tenants.models import Site

    return Site.objects.filter(pk=user.site_id) if locked_site_id(user) else Site.objects.order_by("name")


def site_options(user):
    return [{"id": str(s.id), "name": s.name} for s in user_sites(user)]
