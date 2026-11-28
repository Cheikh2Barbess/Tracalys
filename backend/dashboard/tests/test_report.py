"""Rapport de periode imprimable, export CSV journalise.

Criteres d'acceptation :
- le rapport d'un mois reprend, pour ce mois seulement : cible et reel par produit, quantites recues, sechees et
  expediees, rendements, controles qualite, arrets et pannes, lots bloques, producteurs, qualite des donnees.
  Chaque section dit sa source. Il s'imprime en PDF depuis le navigateur ;
- un mois futur ou mal ecrit est refuse ;
- l'export CSV (separateur point-virgule, encodage UTF-8 avec BOM pour Excel) reprend les tableaux du rapport ou
  d'une tuile. Chaque export est enregistre (qui, quoi, quelle periode, combien de lignes), au journal d'audit,
  et ne peut pas etre modifie ;
- l'operateur n'a ni rapport ni export. Une autre entreprise ne voit rien (rapport vide, export vide).
"""

import datetime

import pytest
from django.db import connection
from django.db.utils import DatabaseError
from django.utils import timezone

from audit.models import AuditLog
from conftest import make_user
from core.tenancy import tenant_context
from dashboard.tests.test_reliability import receive, run
from events.models import OutboxEvent
from lots.tests.conftest import client_for
from tenants.models import User

REPORT = "/api/v1/dashboard/report/"
EXPORT = "/api/v1/dashboard/export/"
TARGETS = "/api/v1/dashboard/targets/"


def this_month():
    return timezone.localdate().strftime("%Y-%m")


def with_activity(client, orchard, tenant, user):
    lot = receive(orchard, tenant, user, 100)
    run(client, orchard, [(lot, "500")], "35", 90, 10)
    today = timezone.localdate()
    months = [None] * 12
    months[today.month - 1] = "1000"
    assert client.put(TARGETS, {"article": str(orchard["dried"].id), "year": today.year, "months": months},
                      format="json").status_code == 200


def test_monthly_report_sections(client_a, orchard, tenant_a, admin_a):
    with_activity(client_a, orchard, tenant_a, admin_a)
    body = client_a.get(REPORT, {"month": this_month()}).json()
    assert body["month"] == this_month() and body["company"]
    codes = [s["code"] for s in body["sections"]]
    for code in ("targets", "received", "produced", "yields", "line_stops", "mttr", "blocked", "suppliers",
                 "data_quality"):
        assert code in codes
    targets = next(s for s in body["sections"] if s["code"] == "targets")
    row = targets["tables"][0]["rows"][0]
    assert row[0] == "Mangue séchée vrac" and "35" in str(row[2])  # reel du mois
    assert all(s["source"] for s in body["sections"])


def test_report_month_is_checked(client_a):
    future = (timezone.localdate().replace(day=1) + datetime.timedelta(days=40)).strftime("%Y-%m")
    assert client_a.get(REPORT, {"month": future}).status_code == 400
    assert client_a.get(REPORT, {"month": "2026-13"}).status_code == 400
    assert client_a.get(REPORT).status_code == 200  # mois en cours par defaut


def test_csv_export_is_recorded_and_cannot_be_changed(client_a, orchard, tenant_a, admin_a):
    with_activity(client_a, orchard, tenant_a, admin_a)
    response = client_a.post(EXPORT, {"kind": "report", "month": this_month()}, format="json")
    assert response.status_code == 200
    assert response["Content-Type"].startswith("text/csv")
    assert "attachment" in response["Content-Disposition"]
    text = response.content.decode("utf-8")
    assert text.startswith("﻿") and "Section;" in text and "Mangue séchée vrac" in text
    with tenant_context(tenant_a.id):
        from dashboard.models import DataExport

        export = DataExport.objects.get()
        assert export.kind == "report" and export.row_count > 0 and export.user_id == admin_a.id
        assert AuditLog.objects.filter(entity_type="dashboard.dataexport", action="export").count() == 1
        assert OutboxEvent.objects.filter(event_type="dashboard.data_exported").count() == 1
        with pytest.raises(DatabaseError):
            with connection.cursor() as cursor, transaction_savepoint():
                cursor.execute("UPDATE dashboard_dataexport SET row_count = 0")


def transaction_savepoint():
    from django.db import transaction

    return transaction.atomic()


def test_csv_export_of_one_tile(client_a, orchard, tenant_a, admin_a):
    with_activity(client_a, orchard, tenant_a, admin_a)
    response = client_a.post(EXPORT, {"kind": "tile", "tile": "yields", "days": 30}, format="json")
    assert response.status_code == 200
    assert "Rendements" in response.content.decode("utf-8")
    assert client_a.post(EXPORT, {"kind": "tile", "tile": "inconnue", "days": 30}, format="json").status_code == 400


def test_operator_has_no_report_nor_export(tenant_a):
    operator = client_for(make_user(tenant_a, "op_rep", role=User.Role.OPERATEUR))
    assert operator.get(REPORT).status_code == 403
    assert operator.post(EXPORT, {"kind": "report", "month": this_month()}, format="json").status_code == 403


def test_isolation_between_companies(client_a, client_b, orchard, tenant_a, admin_a):
    with_activity(client_a, orchard, tenant_a, admin_a)
    body = client_b.get(REPORT, {"month": this_month()}).json()
    targets = next(s for s in body["sections"] if s["code"] == "targets")
    assert targets["tables"] == [] or targets["tables"][0]["rows"] == []
    text = client_b.post(EXPORT, {"kind": "report", "month": this_month()}, format="json").content.decode("utf-8")
    assert "Mangue" not in text
