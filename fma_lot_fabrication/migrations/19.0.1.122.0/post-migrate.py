# -*- coding: utf-8 -*-
"""Defait les OF de quincaillerie nes le 21/12/2026 (22/12/2026).

CE QU'ELLE REPARE. La consigne du 21/12 creait un OF de quincaillerie par
lot, qui adoptait les composants des OF d'assemblage. Le metier n'en veut
aucun : il veut UN TRANSFERT de quincaillerie par lot, ce qui n'est pas la
meme chose — le magasin prepare un bon, il ne declare pas un ordre.

ELLE EST SURE PARCE QUE RIEN N'A ETE RECREE. Chaque composant deplace avait
garde son OF d'assemblage d'origine dans ``fma_of_origine_id`` : on le lui
rend, et l'ordre vide est annule. Le chainage des mouvements — collecte,
achat, reception — n'a jamais ete rompu, donc rien n'est rachete.

CE QU'ELLE NE TOUCHE PAS, et qu'elle ECRIT DANS LE LOG plutot que de forcer :
un composant deja preleve, un ordre deja lance. Ces lots restent a regarder
a la main — ils sont nommes dans le log.

LES KITS CHANTIER ne sont pas reecrits ici : « Recalculer l'affaire » ou le
prochain import les remettent en phantom, et les reecrire en masse
declencherait un recalage de tous les OF d'affaire de la base. Les affaires
concernees sont celles generees le 21/12 ; elles sont listees dans le log.
"""
import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    from odoo import api, SUPERUSER_ID
    env = api.Environment(cr, SUPERUSER_ID, {})
    Production = env["mrp.production"]

    ordres = Production.search([
        ("lot_production_type", "=", "quincaillerie"),
        ("state", "not in", ("done", "cancel")),
    ])
    if not ordres:
        _logger.info("Aucun OF de quincaillerie : rien a defaire.")
        return

    rendus, bloques = 0, []
    for ordre in ordres:
        for mouvement in ordre.move_raw_ids:
            if mouvement.state in ("done", "cancel") or mouvement.picked:
                bloques.append("%s / %s (mouvement pris ou termine)" % (
                    ordre.name, mouvement.product_id.display_name))
                continue
            origine = mouvement.fma_of_origine_id
            if not origine or origine.state in ("done", "cancel"):
                bloques.append("%s / %s (sans OF d'origine exploitable)" % (
                    ordre.name, mouvement.product_id.display_name))
                continue
            mouvement.write({
                "raw_material_production_id": origine.id,
                "fma_of_origine_id": False,
            })
            rendus += 1

    ordres.invalidate_recordset(["move_raw_ids"])
    a_annuler = ordres.filtered(
        lambda p: p.state not in ("progress", "to_close", "done")
        and not p.move_raw_ids.filtered(
            lambda m: m.state not in ("done", "cancel")))
    if a_annuler:
        a_annuler.action_cancel()

    restants = ordres - a_annuler
    _logger.info(
        "OF de quincaillerie defaits : %s composant(s) rendu(s) a leur OF "
        "d'assemblage, %s ordre(s) annule(s), %s ordre(s) laisse(s) en "
        "place : %s",
        rendus, len(a_annuler), len(restants),
        ", ".join(restants.mapped("name")) or "aucun")
    for ligne in bloques:
        _logger.warning("Quincaillerie non rendue — %s", ligne)

    affaires = ordres.lot_fabrication_id.sale_order_ids.filtered(
        lambda c: c.order_line.product_id.filtered("fma_kit_affaire"))
    if affaires:
        _logger.info(
            "Affaires Chantier dont le KIT Assemblage est a remettre en "
            "phantom (« Recalculer l'affaire ») : %s",
            ", ".join(affaires.mapped("name")))
