"""Indicateurs du groupe C en donnees fictives (decision du proprietaire, 28/11/2026).

Criteres d'acceptation :
- TRS, micro-arrets, temperatures des sechoirs, energie et eau, ordres de fabrication, livraisons a l'heure,
  maintenance preventive, couts, prevision de fin de saison : des tuiles construites sur les vrais equipements et
  produits, mais avec des chiffres inventes ;
- chaque tuile est marquee fictive (drapeau, titre de source « Données fictives ») ;
- les memes chiffres reviennent a chaque affichage (pas de tirage different a chaque clic) ;
- l'Admin les montre ou les cache (journal d'audit). Cachees par defaut ;
- jamais dans le rapport du mois ni dans l'export CSV ;
- l'operateur ne les voit pas ; une autre entreprise garde son propre reglage.
"""

import pytest

from audit.models import AuditLog
from conftest import make_user
from core.tenancy import tenant_context
from lots.tests.conftest import client_for
from tenants.models import User

DASH = "/api/v1/dashboard/"
OPTIONS = "/api/v1/dashboard/options/"
REPORT = "/api/v1/dashboard/report/"
EXPORT = "/api/v1/dashboard/export/"

FICTIVE = {"fx_oee", "fx_micro_stops", "fx_process", "fx_energy", "fx_orders", "fx_otif", "fx_maintenance",
           "fx_costs", "fx_forecast"}


def tiles(client, **params):
    response = client.get(DASH, params)
    assert response.status_code == 200, response.json()
    return {t["code"]: t for t in response.json()["tiles"]}


@pytest.fixture
def shown(client_a, orchard):
    response = client_a.put(OPTIONS, {"fictive": True}, format="json")
    assert response.status_code == 200, response.json()
    assert response.json()["fictive"] is True
    return response


def test_hidden_by_default(client_a, orchard):
    assert client_a.get(OPTIONS).json()["fictive"] is False
    assert not FICTIVE & set(tiles(client_a))


def test_admin_shows_them_and_each_is_marked(client_a, tenant_a, shown):
    found = tiles(client_a)
    assert FICTIVE <= set(found)
    for code in FICTIVE:
        tile = found[code]
        assert tile["fictive"] is True, code
        assert tile["source"].startswith("Données fictives"), code
        assert not tile["empty"], code
        assert tile["previous"] is None, code  # pas de comparaison sur des chiffres inventes
    # Les vrais sechoirs du client portent les chiffres.
    assert "SEC-1" in str(found["fx_oee"]["detail"])
    with tenant_context(tenant_a.id):
        assert AuditLog.objects.filter(entity_type="dashboard.dashboardoption").count() == 1
    # Les vraies tuiles ne sont pas marquees.
    assert found["received"].get("fictive") in (None, False)


def test_same_numbers_on_every_display(client_a, shown):
    first, second = tiles(client_a), tiles(client_a)
    for code in FICTIVE:
        assert first[code]["value"] == second[code]["value"], code
        assert first[code]["detail"] == second[code]["detail"], code


def test_only_admin_sets_the_option(tenant_a, shown):
    production = client_for(make_user(tenant_a, "chef_fx", role=User.Role.PRODUCTION))
    assert production.get(OPTIONS).status_code == 200
    assert production.put(OPTIONS, {"fictive": False}, format="json").status_code == 403
    assert {"fx_oee", "fx_orders"} <= set(tiles(production))
    operator = client_for(make_user(tenant_a, "op_fx", role=User.Role.OPERATEUR))
    assert not FICTIVE & set(tiles(operator))


def test_never_in_the_report_nor_the_export(client_a, shown):
    sections = client_a.get(REPORT).json()["sections"]
    assert not FICTIVE & {s["code"] for s in sections}
    response = client_a.post(EXPORT, {"kind": "tile", "tile": "fx_oee", "days": 30}, format="json")
    assert response.status_code == 400


def test_hiding_them_again(client_a, shown):
    assert client_a.put(OPTIONS, {"fictive": False}, format="json").status_code == 200
    assert not FICTIVE & set(tiles(client_a))


def test_isolation_between_companies(client_b, shown):
    assert client_b.get(OPTIONS).json()["fictive"] is False
    assert not FICTIVE & set(tiles(client_b))
