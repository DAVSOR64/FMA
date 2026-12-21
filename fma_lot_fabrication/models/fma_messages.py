# -*- coding: utf-8 -*-
"""Interrupteur des messages automatiques des lots (21/12/2026).

Les lots postaient des dizaines de notes (ecarts de debit, controle des
quantites, regroupements d'achats, planification...). Le metier n'en veut
plus : tout passe par _fma_note, qui ne poste que si le parametre systeme
« fma_lot_fabrication.messages_automatiques » vaut 1. Sinon la note part
dans le log Odoo.sh, rien dans le fil.

POURQUOI UN INTERRUPTEUR ET NON UNE SUPPRESSION. Les notes disent ce que le
code a fait — quel achat il a coupe, quelle date il a posee. Le jour ou un
chiffre parait faux, les rallumer par le parametre systeme suffit : pas de
build, pas de livraison. Et tant qu'elles sont eteintes, le log Odoo.sh les
garde, prefixees de « [FMA lot] ».

Les anciennes notes ne sont pas effacees : l'historique des fils reste.
"""
import logging

from odoo import models
from odoo.tools import html2plaintext

_logger = logging.getLogger(__name__)

PARAM_MESSAGES = "fma_lot_fabrication.messages_automatiques"


class MailThread(models.AbstractModel):
    _inherit = "mail.thread"

    def _fma_messages_actifs(self):
        return self.env["ir.config_parameter"].sudo().get_param(
            PARAM_MESSAGES, "0") == "1"

    def _fma_note(self, body=None, **kwargs):
        if self._fma_messages_actifs():
            return self.message_post(body=body, **kwargs)
        for rec in self:
            _logger.info("[FMA lot] %s,%s : %s", rec._name, rec.id,
                         html2plaintext(str(body or ""))[:500])
        return self.env["mail.message"]
