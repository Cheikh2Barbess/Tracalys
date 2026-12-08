"""Graphiques business (PR 1) : Pareto, bullet, boite a moustaches, courbe de Lorenz.

Criteres d'acceptation :
- le Pareto trie les causes de la plus lourde a la plus legere et donne le cumul en % (100 % a la fin) ;
- la boite a moustaches donne mediane, quartiles et valeurs isolees calcules sur les mesures enregistrees ;
- la courbe de Lorenz va de 0 a 100 %, son indice de Gini vaut 0 quand tous livrent autant ;
- le bullet chart reprend les zones rouge, jaune, verte du seuil reglable de l'entreprise ;
- les tuiles montrent ces graphiques, la courbe d'evolution reste disponible, repliee ;
- rien n'est invente : sans donnee, pas de graphique.
"""

import pytest

from dashboard import charts
from dashboard.indicators import BAD, HIGHER, LOWER, OK, WARN
from dashboard.tests.test_dashboard import tiles
from shipping.tests.test_shipments_and_recall import chain, qc_ok, run, ship  # noqa: F401 (fixture)


def test_pareto_sorts_and_accumulates():
    p = charts.pareto("Causes", "h", [{"label": "A", "value": 1}, {"label": "B", "value": 3},
                                      {"label": "C", "value": 0}, {"label": "D", "value": 6}])
    assert [b["label"] for b in p["bars"]] == ["D", "B", "A"]  # la valeur nulle n'est pas une cause
    assert [b["cumul_pct"] for b in p["bars"]] == [60.0, 90.0, 100.0]


def test_box_stats_quartiles_and_outliers():
    s = charts.box_stats([1, 2, 3, 4, 5, 6, 7, 8, 100])
    assert s["median"] == 5 and s["q1"] == 3 and s["q3"] == 7
    assert s["outliers"] == [100] and s["max"] == 8 and s["n"] == 9
    assert charts.box_stats([]) is None
    one = charts.box_stats([4.2])
    assert one["median"] == one["q1"] == one["q3"] == 4.2


def test_lorenz_equal_suppliers_give_gini_zero_and_concentration_is_reported():
    equal = charts.lorenz("x", "kg", [{"value": 10}] * 5)
    assert equal["gini"] == 0 and equal["points"][0] == {"x": 0.0, "y": 0.0}
    assert equal["points"][-1] == {"x": 100.0, "y": 100.0}
    skewed = charts.lorenz("x", "kg", [{"value": 1}, {"value": 1}, {"value": 1}, {"value": 1}, {"value": 96}])
    assert skewed["top_count"] == 1 and skewed["top_share"] == 96.0 and skewed["gini"] > 0.7
    assert charts.lorenz("x", "kg", [{"value": 10}]) is None  # un seul fournisseur : rien a comparer


def test_threshold_zones_follow_direction():
    higher = charts.threshold_zones({"direction": HIGHER, "green": 95, "red": 85}, 100)
    assert [(z["from"], z["to"], z["status"]) for z in higher] == [(0, 85, BAD), (85, 95, WARN), (95, 100, OK)]
    lower = charts.threshold_zones({"direction": LOWER, "green": 5, "red": 15}, 20)
    assert [z["status"] for z in lower] == [OK, WARN, BAD]


def test_tiles_show_business_charts_and_keep_trend_folded(client_a, orchard, chain):
    found = tiles(client_a)
    qc = found["qc"]["detail"]
    assert qc[0]["kind"] == "bullet" and qc[0]["items"][0]["value"] == 100
    assert {z["status"] for z in qc[0]["items"][0]["zones"]} == {OK, WARN, BAD}
    line = next(d for d in qc if d["kind"] == "line")
    assert line["fold"] is True
    yields = found["yields"]["detail"]
    box = next(d for d in yields if d["kind"] == "boxplot")
    group = box["groups"][0]
    # Deux sechages : 100 kg et 95 kg pour 1300 kg, fourchette de l'article 5,5 a 7,7 %.
    assert group["n"] == 2 and group["low"] == 5.5 and group["high"] == 7.7
    assert 7.3 < group["median"] < 7.7
    produced = found["produced"]["detail"]
    assert produced[0]["kind"] == "bars" and next(d for d in produced if d["kind"] == "line")["fold"] is True


def test_quality_failures_get_a_pareto_of_criteria(client_a, chain):
    lot_id = chain["c1"]["output_lot_id"]
    assert client_a.post(f"/api/v1/lots/{lot_id}/quality-checks/", {"checks": {"humidite": "nok"}},
                         format="json").status_code == 201
    qc = tiles(client_a)["qc"]["detail"]
    pareto = next(d for d in qc if d["kind"] == "pareto")
    assert pareto["bars"][0]["value"] == 1 and pareto["bars"][0]["cumul_pct"] == 100


def test_other_company_charts_stay_empty(client_a, client_b, chain):
    # Les graphiques viennent des donnees de l'entreprise : B n'a rien, donc ni bullet ni boite.
    found = tiles(client_b)
    assert found["qc"]["empty"] and not found["qc"]["detail"]
    assert found["yields"]["empty"]


def test_stock_bullet_zones_follow_admin_levels():
    from types import SimpleNamespace

    from dashboard.stock_selectors import level_bullet

    item = level_bullet("Mangue", 120, SimpleNamespace(minimum=100, safety=200, maximum=500), WARN, "kg")
    assert [(z["from"], z["to"], z["status"]) for z in item["zones"]][:3] == [
        (0, 100, BAD), (100, 200, WARN), (200, 500, OK)]
    assert item["zones"][-1]["status"] == WARN  # au-dessus du maximum : surstock
    assert [m["label"] for m in item["marks"]] == ["Minimum", "Sécurité", "Maximum"]


# Partie 2 : Sankey, entonnoir, VSM, radar ------------------------------------------------------------


def test_sankey_columns_and_node_values():
    s = charts.sankey("Flux", "kg", [
        {"source": "Réception", "target": "Lavage", "value": 1000},
        {"source": "Lavage", "target": "Séchage", "value": 900},
        {"source": "Lavage", "target": "Pertes", "value": 100},
        {"source": "Séchage", "target": "Expédié", "value": 0},
    ])
    nodes = {n["name"]: n for n in s["nodes"]}
    assert nodes["Réception"]["column"] == 0 and nodes["Séchage"]["column"] == 2
    assert nodes["Lavage"]["value"] == 1000 and "Expédié" not in nodes  # lien nul ignore
    assert charts.sankey("x", "kg", []) is None


def test_funnel_shares():
    f = charts.funnel("x", "lots", [{"label": "A", "value": 10}, {"label": "B", "value": 8},
                                    {"label": "C", "value": 4}])
    assert [st["pct_first"] for st in f["stages"]] == [100.0, 80.0, 40.0]
    assert f["stages"][2]["pct_prev"] == 50.0 and f["stages"][0]["pct_prev"] is None


def test_vsm_lead_time_and_value_added_ratio():
    v = charts.vsm("x", [{"label": "Lavage", "process_h": 2, "wait_h": 6, "runs": 3, "stock_kg": None, "status": "ok"},
                         {"label": "Séchage", "process_h": 18, "wait_h": 14, "runs": 2, "stock_kg": 50,
                          "status": "warn"}])
    assert v["lead_h"] == 40 and v["process_h"] == 20 and v["va_pct"] == 50.0


def test_radar_needs_three_axes_and_data():
    assert charts.radar("x", "%", ["a", "b"], [{"name": "S", "values": [1, 2]}]) is None
    assert charts.radar("x", "%", ["a", "b", "c"], [{"name": "S", "values": [None, None, None]}]) is None
    r = charts.radar("x", "%", ["a", "b", "c"], [{"name": "S", "values": [90, None, 75.55]}])
    assert r["series"][0]["values"] == [90, None, 75.5]


def test_tiles_show_sankey_and_funnel_from_recorded_data(client_a, orchard, chain):
    c1 = chain["c1"]["output_lot_id"]
    assert ship(client_a, orchard, [(c1, "10")], bill_of_lading="BL-1").status_code == 201
    found = tiles(client_a)
    sankey = next(d for d in found["yields"]["detail"] if d["kind"] == "sankey")
    links = {(lk["source"], lk["target"]): lk["value"] for lk in sankey["links"]}
    # 2 x 1300 kg recus passent au sechage, 195 kg en sortent : 2405 kg d'eau evaporee et de pertes.
    assert links[("Réception", "Séchage")] == 2600
    assert links[("Séchage", "Pertes et eau évaporée")] == 2405
    funnel = next(d for d in found["shipped"]["detail"] if d["kind"] == "funnel")
    values = [s["value"] for s in funnel["stages"]]
    assert values == sorted(values, reverse=True) and values[-1] >= 1


def test_isolation_sankey_of_other_company_is_empty(client_b, chain):
    assert tiles(client_b)["yields"]["empty"]
