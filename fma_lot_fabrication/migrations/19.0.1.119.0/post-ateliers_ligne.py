# -*- coding: utf-8 -*-
"""Recopie le calendrier des ateliers de site sur les ateliers « site+ligne ».

Les six ateliers sont declares en XML, mais leur calendrier ne peut pas
l'etre : il faut aller lire celui de l'atelier de site deja en place — LRE,
CBM ou REM —, cree a la main chez le client et donc sans identifiant externe.

Ne touche qu'aux ateliers SANS calendrier : si quelqu'un en a deja pose un,
c'est lui qui a raison.
"""
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

#: {code du nouvel atelier: code de l'atelier de site dont on herite}
PARENTS = {
    "LRE-CHANTIER": "LRE",
    "LRE-DIFFUS": "LRE",
    "CBM-CHANTIER": "CBM",
    "CBM-DIFFUS": "CBM",
    "REM-CHANTIER": "REM",
    "REM-DIFFUS": "REM",
}


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    Atelier = env["fma.atelier"]
    poses = 0
    for code, parent in PARENTS.items():
        nouveau = Atelier.search([("code", "=ilike", code)])
        if not nouveau:
            continue
        source = Atelier.search(
            [("code", "=ilike", parent), ("calendar_id", "!=", False)],
            limit=1)
        if not source:
            continue
        a_poser = nouveau.filtered(lambda a: not a.calendar_id)
        if a_poser:
            a_poser.calendar_id = source.calendar_id
            poses += len(a_poser)
    _logger.info(
        "Ateliers ligne : calendrier pose sur %s atelier(s).", poses)
