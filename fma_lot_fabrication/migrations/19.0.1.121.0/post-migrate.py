# -*- coding: utf-8 -*-
"""Coupe les messages automatiques des lots (21/12/2026).

Trois gestes, et rien d'autre :

* le parametre systeme passe a « 0 » — c'est lui que lisent toutes les
  notes du module ; le poser ici, et non dans les donnees du module, le
  laisse modifiable sans qu'une mise a jour le rende a sa valeur ;
* le cron du controle des quantites est desactive : il ne servait qu'a
  poster ;
* les activites « Controle des quantites » encore ouvertes sont retirees.
  Elles attendent dans la liste de taches de quelqu'un, et plus personne ne
  les refermera : le controle ne poste plus.

Les notes deja postees restent dans les fils. On n'en cree plus, on
n'efface pas l'historique.
"""
import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    from odoo import api, SUPERUSER_ID
    env = api.Environment(cr, SUPERUSER_ID, {})
    env["ir.config_parameter"].sudo().set_param(
        "fma_lot_fabrication.messages_automatiques", "0")
    cron = env.ref("fma_lot_fabrication.ir_cron_controle_quantites",
                   raise_if_not_found=False)
    if cron:
        cron.active = False
    activites = env["mail.activity"].search([
        ("res_model", "=", "fma.lot.fabrication"),
        ("summary", "ilike", "Contrôle des quantités"),
    ])
    nb = len(activites)
    activites.unlink()
    _logger.info(
        "Messages des lots coupes : cron desactive, %s activite(s) de "
        "controle retiree(s).", nb)
