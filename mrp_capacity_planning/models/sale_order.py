# -*- coding: utf-8 -*-
import logging
from datetime import timedelta
from odoo import models, fields

from .mrp_production import JOURS_SECURITE_LIVRAISON

_logger = logging.getLogger(__name__)


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    def action_confirm(self):
        """
        Déclenche la planification automatique des OF après confirmation du devis.
        La planification se fait depuis la date promise (SO.commitment_date),
        sans écrire de champ sur l'OF.
        """
        for order in self:
            _logger.info("=== Validation commande %s ===", order.name)

        res = super().action_confirm()

        for order in self:
            # 1) Déterminer une date "cible" de livraison
            # Priorité: commitment_date du SO (vraie promesse)
            # L'engagement d'abord — « Livraison prevue le », soit delai +
            # BPE, recopie dans commitment_date. so_date_de_livraison_prevu
            # ne vient qu'en secours : il portait aussi la date planifiee du
            # BL, donc on ne pouvait pas savoir ce qu'il disait.
            commitment_dt = order.commitment_date \
                or getattr(order, "so_date_de_livraison_prevu", False) \
                or getattr(order, "x_studio_date_de_livraison_prevu", False)

            # Fallback: si pas de commitment_date, construire une date via délai max des lignes
            if not commitment_dt:
                leads = order.order_line.mapped('customer_lead')
                lead_days = int(max(leads)) if leads else 0
                commitment_dt = fields.Datetime.to_datetime(order.date_order) + timedelta(days=lead_days)
                _logger.info("SO %s sans commitment_date -> fallback (date_order + %s j) = %s",
                             order.name, lead_days, commitment_dt)

            # 2) Récupérer les OF liés à la commande
            # procurement_group_id n'existe plus ni sur sale.order ni sur
            # mrp.production en v19 — on cherche via sale_line_id (sale_mrp,
            # présent en v18 comme en v19), puis via les pickings, puis par origin.
            productions = self.env['mrp.production']

            if 'sale_line_id' in self.env['mrp.production']._fields:
                productions = self.env['mrp.production'].search([
                    ('sale_line_id.order_id', '=', order.id),
                    ('state', 'in', ['draft', 'confirmed']),
                ])

            if not productions and order.picking_ids and 'group_id' in self.env['stock.picking']._fields \
                    and 'procurement_group_id' in self.env['mrp.production']._fields:
                group_ids = order.picking_ids.mapped('group_id').ids
                if group_ids:
                    productions = self.env['mrp.production'].search([
                        ('procurement_group_id', 'in', group_ids),
                        ('state', 'in', ['draft', 'confirmed']),
                    ])

            if not productions:
                productions = self.env['mrp.production'].search([
                    ('origin', '=', order.name),
                    ('state', 'in', ['draft', 'confirmed']),
                ])

            if not productions:
                _logger.info("Commande %s : aucun OF trouvé", order.name)
                continue

            _logger.info("Commande %s : %d OF(s) trouvé(s), lancement planification",
                         order.name, len(productions))

            for mo in productions:
                try:
                    mo.compute_macro_schedule_from_sale(
                        order,
                        security_days=JOURS_SECURITE_LIVRAISON)
                    _logger.info("OF %s planifié avec succès", mo.name)
                except Exception as e:
                    _logger.exception("Erreur planification OF %s : %s", mo.name, str(e))

        return res
