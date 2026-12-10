# -*- coding: utf-8 -*-
"""LOGIKAL dit 12, Odoo met 12 — la base relue dans le fichier LOGIKAL.

POURQUOI LA 1.60.19 N'A RIEN REMIS. Elle relisait les rapports de reprise
dans le fil des lots. Or Odoo ECHAPPE un corps de message poste en texte :
« <b>…</b><br/>TGY1202 : 12.0 → 10.0 » y est stocke « &lt;b&gt;… ». Le
decoupage en lignes se faisait AVANT le desechappement : tout le rapport
tenait sur une ligne, l'article lu valait « <b>Besoin matière…<br/>TGY1202 »,
et aucun article du lot ne portait ce nom. Rien n'etait retabli : essai du
10/12 sur A26-03-01194/1, toujours 10 barres pour 12.

CE QUE CELLE-CI FAIT, DANS CET ORDRE :

1. elle rejoue la 1.60.19 avec la lecture corrigee (desechapper d'abord) ;
2. puis, pour tous les lots vivants, elle RELIT LE FICHIER LOGIKAL importe
   sur leur commande (sqlite.connector) et en recopie les barres dans la
   base (pricer_qty). C'est la seule source qu'Odoo n'a pas pu fausser, et
   elle l'emporte sur le fil ;
3. pour les lots sans OF de debit vivant, elle applique la regle du lot : la
   quantite revient aux barres LOGIKAL (plus l'ecart reel des nomenclatures).
   Les lots dont l'OF de debit vit gardent leur OF ; le bouton « Remettre
   l'OF de débit au niveau LOGIKAL » s'y affiche.

cf. docs/pilotage/regle-barres-lot.md
"""
import importlib.util
import logging
import os

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def _charger(dossier):
    ici = os.path.dirname(os.path.abspath(__file__))
    chemin = os.path.join(os.path.dirname(ici), dossier, "post-migrate.py")
    if not os.path.isfile(chemin):
        return None
    spec = importlib.util.spec_from_file_location(
        "fma_barres_%s" % dossier.replace(".", "_"), chemin)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})

    # 1. La 1.60.19, avec la lecture du fil corrigee. Elle vit sous un autre
    #    numero sur la lignee de la pre-prod : on la cherche par son texte.
    racine = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ici = os.path.basename(os.path.dirname(os.path.abspath(__file__)))
    for dossier in sorted(os.listdir(racine)):
        chemin = os.path.join(racine, dossier, "post-migrate.py")
        if dossier == ici or not os.path.isfile(chemin):
            continue
        with open(chemin, encoding="utf-8") as fichier:
            if "LOGIKAL dit 12, Odoo met 12 : la base" not in fichier.read():
                continue
        module = _charger(dossier)
        try:
            module.migrate(cr, version)
        except Exception:  # noqa: BLE001 — le fichier LOGIKAL suit
            _logger.exception("Relecture du fil (%s)", dossier)
        break

    # 2. Le fichier LOGIKAL lui-meme, sur tous les lots vivants.
    lots = env["fma.lot.fabrication"].search([
        ("state", "not in", ("done", "cancel")),
        ("material_line_ids", "!=", False),
    ])
    cache, rebases, remis, a_aligner = {}, 0, 0, []
    for rang, lot in enumerate(lots, start=1):
        try:
            with cr.savepoint():
                changes = lot._rafraichir_base_logikal(cache=cache)
                rebases += len(changes)
                if lot._of_debit_actif():
                    if lot.of_debit_sous_logikal:
                        a_aligner.append(lot)
                    continue
                avant = {l.id: l.product_qty for l in lot.material_line_ids}
                lot._reprendre_nomenclatures_debit()
                if any(avant.get(l.id) != l.product_qty
                       for l in lot.material_line_ids):
                    remis += 1
        except Exception:  # noqa: BLE001 — un lot ne doit pas tout arreter
            _logger.exception("Base LOGIKAL du lot %s", lot.display_name)
        if rang % 50 == 0:
            _logger.info("Fichier LOGIKAL relu : %s / %s lot(s).",
                         rang, len(lots))

    _logger.info(
        "Fichier LOGIKAL : %s ligne(s) rebasees, %s lot(s) remis au plan de "
        "coupe, %s lot(s) dont l'OF de debit est a remettre a niveau.",
        rebases, remis, len(a_aligner))
    if a_aligner:
        _logger.warning(
            "OF DE DEBIT A REMETTRE AU NIVEAU LOGIKAL : %s",
            ", ".join(sorted(lot.display_name for lot in a_aligner)))
