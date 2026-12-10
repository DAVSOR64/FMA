# -*- coding: utf-8 -*-
"""LOGIKAL dit 12, Odoo met 12 : la base rétablie sur TOUS les lots recalculés.

CE QUE LA MIGRATION PRECEDENTE A LAISSE. La 1.60.18 a remis au plan de coupe
les lots recalcules du 02 au 09/12/2026 dont l'OF de debit n'etait pas sorti.
Pour les autres, elle n'a rien touche — c'etait voulu —, mais elle leur a
donne comme BASE LOGIKAL (pricer_qty) la quantite du jour, c'est-a-dire le
chiffre faux. Supprimer puis regenerer leurs OF redonnait donc ce chiffre :
sur A26-03-01194/1, essaye en prod le 10/12, 10 barres de TGY1202 pour 12 au
plan de coupe, et 5 de TGY1208 pour 6.

CE QUE CELLE-CI FAIT. Pour chaque lot qui porte un rapport de reprise depuis
le 02/12, elle relit ce rapport — le PREMIER message qui cite un article dit
l'etat d'avant, donc LOGIKAL — et :

* ecrit la BASE (pricer_qty, pricer_debit_length) sur toutes ses lignes, OF
  de debit sorti ou non ;
* si le lot n'a pas d'OF de debit vivant, remet aussi la quantite et les
  metres, et pose le repere des nomenclatures sur la mesure LOGIKAL ;
* si l'OF de debit est vivant, ne touche ni a la quantite ni a l'OF : le
  bouton « Remettre l'OF de débit au niveau LOGIKAL » est fait pour cela.

La lecture du fil est celle de la migration precedente, chargee depuis son
fichier : un seul motif pour reconnaitre les rapports, pas deux copies qui
divergeraient.

cf. docs/pilotage/regle-barres-lot.md
"""
import importlib.util
import logging
import os

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def _migration_precedente():
    """Le module de la migration qui sait lire les rapports de reprise.

    Elle vit en 19.0.1.60.18 sur main et sous un autre numero sur la lignee
    de la pre-prod : on la cherche par ce qu'elle definit, pas par son nom.
    """
    ici = os.path.dirname(os.path.abspath(__file__))
    racine = os.path.dirname(ici)
    for dossier in sorted(os.listdir(racine)):
        chemin = os.path.join(racine, dossier, "post-migrate.py")
        if os.path.join(racine, dossier) == ici or not os.path.isfile(chemin):
            continue
        with open(chemin, encoding="utf-8") as fichier:
            if "def _lire_les_reprises" not in fichier.read():
                continue
        spec = importlib.util.spec_from_file_location(
            "fma_reprises_barres_%s" % dossier.replace(".", "_"), chemin)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    raise RuntimeError(
        "Migration des barres introuvable : aucun post-migrate.py ne "
        "definit _lire_les_reprises.")


def _of_debit_vivant(lot):
    return lot.production_ids.filtered(
        lambda p: p.lot_production_type == "debit" and p.state != "cancel")[:1]


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    precedente = _migration_precedente()
    reprises = precedente._lire_les_reprises(env)
    _logger.info("Base LOGIKAL : %s lot(s) portent un rapport de reprise.",
                 len(reprises))

    bases, remis, a_aligner = 0, [], []
    for lot, trace in reprises.items():
        try:
            with cr.savepoint():
                debit = _of_debit_vivant(lot)
                detail = []
                for ligne in lot.material_line_ids:
                    avant = trace["ajustees"].get(
                        ligne.product_id.display_name)
                    if not avant or avant[0] <= 0:
                        continue
                    barres, metres = avant
                    valeurs = {"pricer_qty": barres,
                               "pricer_debit_length": metres}
                    if not debit:
                        valeurs.update(product_qty=barres,
                                       debit_length=metres)
                    if abs(ligne.product_qty - barres) > 1e-6:
                        detail.append((ligne.product_id.display_name,
                                       ligne.product_qty, barres))
                    ligne.write(valeurs)
                    bases += 1
                if not debit:
                    precedente._poser_le_repere(lot, depuis_logikal=True)
                if not detail:
                    continue
                lignes = "".join(
                    "<tr><td>%s</td><td class='text-end'>%s</td>"
                    "<td class='text-end'><b>%s</b></td></tr>" % d
                    for d in detail)
                if debit:
                    a_aligner.append(lot)
                    corps = (
                        "<b>Base LOGIKAL rétablie</b><br/>L'OF de débit %s "
                        "est vivant : il n'a pas été modifié. Utilisez « "
                        "Remettre l'OF de débit au niveau LOGIKAL » sur le "
                        "lot." % debit.display_name)
                else:
                    remis.append(lot)
                    corps = ("<b>Barres rétablies au plan de coupe "
                             "LOGIKAL</b><br/>LOGIKAL dit ces quantités, "
                             "Odoo les reprend.")
                lot.message_post(
                    body=corps + (
                        "<table class='table table-sm'><thead><tr>"
                        "<th>Article</th><th class='text-end'>Aujourd'hui"
                        "</th><th class='text-end'>LOGIKAL</th></tr>"
                        "</thead><tbody>%s</tbody></table>" % lignes),
                    subtype_xmlid="mail.mt_note")
        except Exception:  # noqa: BLE001 — un lot ne doit pas tout arreter
            _logger.exception("Base LOGIKAL du lot %s", lot.display_name)

    _logger.info(
        "Base LOGIKAL : %s ligne(s) rebasees, %s lot(s) remis au plan de "
        "coupe, %s lot(s) dont l'OF de debit est a remettre a niveau.",
        bases, len(remis), len(a_aligner))
    if a_aligner:
        _logger.warning(
            "OF DE DEBIT A REMETTRE AU NIVEAU LOGIKAL : %s",
            ", ".join(sorted(lot.display_name for lot in a_aligner)))
