# -*- coding: utf-8 -*-
"""Ligne Chantier : un OF de debit et UN OF d'assemblage par affaire.

Le Diffus fabrique menuiserie par menuiserie : un ordre d'assemblage par
exemplaire, chacun avec son numero de serie. Le Chantier fabrique l'affaire
d'un bloc. L'atelier ne declare que deux ordres — le debit, deja unique par
lot, et un assemblage pour toute l'affaire —, et le lot de production est
envoye en une fois.

CE QUI NE CHANGE PAS : la nomenclature reste sur chaque ligne de vente, et
l'approvisionnement standard cree toujours un OF par menuiserie a la
confirmation de la commande. C'est lui qui porte la nomenclature, la gamme et,
surtout, le lien avec le bon de livraison (MTO).

CE QUI CHANGE : une fois ces ordres confirmes, le lot les VIDE dans un ordre
d'affaire. On ne recree rien, on DEPLACE :

* les composants (l'ensemble debite de chaque repere compris) : le besoin
  matiere est exactement celui du Diffus ;
* les operations, cumulees par poste : la charge par poste est la meme, la
  planification aussi ;
* les produits finis — les menuiseries — qui deviennent des co-produits de
  l'ordre d'affaire. Leur mouvement est le meme enregistrement : son lien vers
  la livraison est intact.

Chaque menuiserie garde un numero de serie, donc une etiquette et un casier.
Les ordres vides sont ensuite annules.
"""
import logging

from odoo import Command, _, api, fields, models
from odoo.tools import float_is_zero

from .fma_lot_fabrication import date_start_fname, uom_fname

_logger = logging.getLogger(__name__)


class MrpProduction(models.Model):
    _inherit = "mrp.production"

    fma_of_affaire = fields.Boolean(
        string="OF d'affaire (Chantier)",
        copy=False,
        index=True,
        readonly=True,
        help="Ordre d'assemblage unique d'une affaire de la ligne Chantier. "
        "Les menuiseries en sortent en co-produits, chacune avec son "
        "numero de serie.",
    )
    fma_series_menuiserie_ids = fields.Many2many(
        "stock.lot",
        "fma_mrp_production_serie_menuiserie_rel",
        "production_id",
        "lot_id",
        string="Numéros des menuiseries",
        copy=False,
        readonly=True,
        help="Les numeros de serie que l'OF d'affaire produit en "
        "co-produits : un par menuiserie. Les etiquettes et le scan s'y "
        "appuient.",
    )

    def _fma_poser_series_coproduits(self):
        """Pose chaque numero de serie sur la ligne de son co-produit.

        Odoo exige, a la cloture, un numero par exemplaire suivi. Pour
        l'article de l'ordre, c'est lot_producing_ids ; pour un co-produit,
        ce sont ses lignes de mouvement. On les pose ici, une par numero, en
        remplacant celles qu'Odoo aurait creees sans numero en recalculant la
        quantite produite.

        Appele juste avant la cloture : c'est le seul moment ou l'on est sur
        qu'Odoo ne les reecrira plus.
        """
        for ordre in self.filtered("fma_of_affaire"):
            for move in ordre.move_finished_ids.filtered(
                lambda m: m.product_id != ordre.product_id
                and m.product_id.tracking == "serial"
                and m.state not in ("done", "cancel")
            ):
                series = ordre.fma_series_menuiserie_ids.filtered(
                    lambda s: s.product_id == move.product_id)
                if not series:
                    continue
                deja = move.move_line_ids.filtered("lot_id").lot_id
                move.move_line_ids.filtered(lambda l: not l.lot_id).unlink()
                manquants = series - deja
                if manquants:
                    move.move_line_ids = [
                        Command.create({
                            "product_id": move.product_id.id,
                            "lot_id": serie.id,
                            "quantity": 1.0,
                            "product_uom_id": move.product_id.uom_id.id,
                            "location_id": move.location_id.id,
                            "location_dest_id": move.location_dest_id.id,
                            "picked": True,
                        })
                        for serie in manquants
                    ]
                move.picked = True

    def button_mark_done(self):
        self._fma_poser_series_coproduits()
        return super().button_mark_done()


class FmaLotFabrication(models.Model):
    _inherit = "fma.lot.fabrication"

    def _est_chantier(self):
        self.ensure_one()
        return self.fma_ligne_production == "chantier"

    # ------------------------------------------------------------------
    # L'article de l'ordre d'affaire
    # ------------------------------------------------------------------
    def _get_product_assemblage_lot(self):
        """« <commande>_ASM », l'etiquette de l'ordre d'assemblage d'affaire.

        Meme raison d'etre que « <commande>_DEB » pour le debit : Odoo exige
        qu'un ordre produise un article, l'assemblage d'une affaire en sort
        autant qu'elle compte de menuiseries. Elles sortent en co-produits et
        emportent tout le cout ; l'article de l'ordre n'est qu'une etiquette,
        NON STOCKABLE, pour ne pas laisser de quantite fantome en stock.
        """
        self.ensure_one()
        commande = self.sale_order_ids.sorted("id")[:1]
        nom = commande.name or self.name or ""
        reference = "%s_ASM" % nom
        Article = self.env["product.product"]
        article = Article.search([("default_code", "=", reference)], limit=1)
        if article:
            return article
        modele = self._get_product_debit_lot_generique()
        return Article.create({
            "name": "Assemblage de l'affaire — %s" % nom,
            "default_code": reference,
            "type": modele.type,
            "is_storable": False,
            "categ_id": modele.categ_id.id,
            "uom_id": modele.uom_id.id,
            "purchase_ok": False,
            "sale_ok": False,
            "company_id": False,
        })

    @api.model
    def _parts_de_cout_coproduits(self, poids):
        """{cle: part en %} au prorata de ``poids``, somme <= 100.

        Meme arrondi que pour le debit (cf. _parts_de_cout_debit) : au
        centieme, l'ecart au plus gros, et jamais plus de 100 — Odoo refuse.
        """
        total = sum(poids.values())
        if total <= 0:
            return {}
        centiemes = {k: int(round(10000.0 * p / total)) for k, p in poids.items()}
        plus_gros = max(poids, key=lambda k: poids[k])
        centiemes[plus_gros] += 10000 - sum(centiemes.values())
        parts = {k: c / 100.0 for k, c in centiemes.items()}
        while sum(parts.values()) > 100.0 and parts[plus_gros] >= 0.01:
            parts[plus_gros] = round(parts[plus_gros] - 0.01, 2)
        return parts

    def _fma_annuler_ordres_vides(self, ordres):
        """Annule des OF dont tous les mouvements ont ete deplaces.

        L'etat d'un OF est calcule a partir de ses mouvements de produit
        fini : sans aucun mouvement, action_cancel() le laisse « Confirme ».
        On pose donc l'etat a la main sur ceux qui restent ouverts.
        """
        ordres = ordres.filtered(lambda p: p.state not in ("done", "cancel"))
        if not ordres:
            return
        ordres.workorder_ids.filtered(
            lambda w: w.state not in ("done", "cancel")).unlink()
        ordres.action_cancel()
        ordres.filtered(lambda p: p.state != "cancel").write(
            {"state": "cancel"})

    # ------------------------------------------------------------------
    # L'absorption
    # ------------------------------------------------------------------
    def _absorber_assemblages_chantier(self):
        """Vide les OF d'assemblage par menuiserie dans l'OF de l'affaire.

        Rend l'OF d'affaire, ou un recordset vide quand il n'y a rien a
        faire. Idempotent : relance apres « Completer les OF », elle absorbe
        les seuls ordres nouveaux dans l'OF d'affaire existant, tant qu'il
        n'a pas demarre.

        Un ordre deja DEMARRE (operation pointee, quantite produite) n'est
        pas absorbe : on ne deplace pas un travail en cours. Il reste a part,
        et le fil du lot le dit.
        """
        self.ensure_one()
        Production = self.env["mrp.production"]
        assemblages = self.production_assembly_ids.filtered(
            lambda p: p.state not in ("done", "cancel"))
        affaire = assemblages.filtered("fma_of_affaire")[:1]
        candidats = assemblages - assemblages.filtered("fma_of_affaire")
        # Un ordre deja vide par une absorption precedente (plus aucun
        # mouvement actif) n'a plus rien a donner : on le ferme, sans
        # recompter sa quantite dans l'OF d'affaire.
        vides = candidats.filtered(lambda p: not (
            p.move_raw_ids | p.move_finished_ids).filtered(
                lambda m: m.state not in ("done", "cancel")))
        if vides:
            self._fma_annuler_ordres_vides(vides)
            candidats -= vides
        demarres = candidats.filtered(
            lambda p: p.state != "confirmed"
            or p.workorder_ids.time_ids
            or p.lot_producing_ids
        )
        enfants = candidats - demarres
        if demarres:
            self.message_post(body=_(
                "Chantier : %(liste)s déjà démarré(s) ou numéroté(s), "
                "non regroupé(s) dans l'OF d'affaire.",
                liste=", ".join(demarres.mapped("display_name")),
            ))
        if not enfants:
            return affaire
        if affaire and affaire.state not in ("confirmed",):
            self.message_post(body=_(
                "Chantier : l'OF d'affaire %(of)s a démarré, les nouveaux "
                "ordres %(liste)s restent à part.",
                of=affaire.display_name,
                liste=", ".join(enfants.mapped("display_name")),
            ))
            return affaire

        # 1. L'ordre d'affaire, s'il n'existe pas encore.
        if not affaire:
            modele = enfants.sorted("id")[:1]
            vals = self._common_production_vals(modele.picking_type_id)
            article = self._get_product_assemblage_lot()
            quantite = sum(enfants.mapped("product_qty")) or 1.0
            champ_debut = date_start_fname(Production)
            debut = min(
                (p[champ_debut] for p in enfants if p[champ_debut]),
                default=False)
            vals.update({
                "product_id": article.id,
                "product_qty": quantite,
                uom_fname(Production): article.uom_id.id,
                "bom_id": False,
                "lot_production_type": "assemblage",
                "fma_of_affaire": True,
                "location_src_id": modele.location_src_id.id,
                "location_dest_id": modele.location_dest_id.id,
            })
            if debut:
                vals[champ_debut] = debut
            affaire = Production.create(vals)
            affaire.action_confirm()
        else:
            affaire.product_qty = (
                affaire.product_qty + sum(enfants.mapped("product_qty")))

        # 2. Les operations, cumulees par poste et par nom. Lues AVANT de
        #    deplacer les mouvements, qui y sont rattaches.
        cumul = {}
        for ot in affaire.workorder_ids | enfants.workorder_ids:
            if ot.state in ("done", "cancel"):
                continue
            cle = (ot.workcenter_id.id, ot.name)
            minutes, sequence = cumul.get(cle, (0.0, ot.sequence))
            cumul[cle] = (minutes + (ot.duration_expected or 0.0),
                          min(sequence, ot.sequence))

        # 3. Les composants et les menuiseries : on DEPLACE les mouvements.
        Move = self.env["stock.move"]
        bruts = enfants.move_raw_ids.filtered(
            lambda m: m.state not in ("done", "cancel"))
        finis = enfants.move_finished_ids.filtered(
            lambda m: m.state not in ("done", "cancel"))
        detacher = {"workorder_id": False}
        if "operation_id" in Move._fields:
            detacher["operation_id"] = False
        bruts.write(dict(detacher, raw_material_production_id=affaire.id))
        finis.write(dict(detacher, production_id=affaire.id))

        # 4. Les operations : celles de l'ordre d'affaire sont refaites a
        #    partir du cumul, celles des ordres vides disparaissent.
        anciennes = (affaire.workorder_ids | enfants.workorder_ids).filtered(
            lambda w: w.state not in ("done", "cancel"))
        anciennes.unlink()
        Workorder = self.env["mrp.workorder"]
        for (poste, nom), (minutes, sequence) in sorted(
                cumul.items(), key=lambda item: item[1][1]):
            if not poste:
                continue
            Workorder.create({
                "name": nom,
                "production_id": affaire.id,
                "workcenter_id": poste,
                "duration_expected": minutes,
                "sequence": sequence,
            })

        # 5. Un numero de serie par menuiserie, au nommage habituel : les
        #    etiquettes et les casiers ne changent pas.
        series = self.env["stock.lot"]
        for move in finis.filtered(
                lambda m: m.product_id.tracking == "serial"):
            nombre = int(round(move.product_uom_qty or 0))
            if nombre >= 1:
                series |= self._numeros_de_serie(move.product_id, nombre)
        if series:
            affaire.fma_series_menuiserie_ids = [Command.link(s.id) for s in series]

        # 6. Le cout va en entier aux menuiseries, au prorata de leur cout
        #    standard ; a defaut, de leurs quantites.
        coproduits = affaire.move_finished_ids.filtered(
            lambda m: m.product_id != affaire.product_id
            and m.state not in ("done", "cancel"))
        poids = {m: (m.product_id.standard_price or 0.0) * m.product_uom_qty
                 for m in coproduits}
        if any(p <= 0 for p in poids.values()):
            poids = {m: m.product_uom_qty for m in coproduits}
        for move, part in self._parts_de_cout_coproduits(poids).items():
            move.cost_share = part

        # 7. Les lignes du lot pointent l'ordre d'affaire, puis les ordres
        #    vides sont annules. Il ne leur reste aucun mouvement : rien ne
        #    se propage a la livraison.
        for ligne in self.line_ids.filtered(
                lambda l: l.production_id in enfants):
            ligne.production_id = affaire
        self._fma_annuler_ordres_vides(enfants)

        # 8. La complexite : celle de toute l'affaire, au format habituel.
        if "x_studio_niveau_de_complexite" in affaire._fields:
            affaire.x_studio_niveau_de_complexite = self._agreger_complexites(
                self.line_ids.filtered(
                    lambda l: not float_is_zero(
                        l.product_qty, precision_digits=2)))

        self.message_post(body=_(
            "Chantier : OF d'assemblage d'affaire %(of)s — %(nb)s ordre(s) "
            "regroupé(s), %(series)s menuiserie(s) numérotée(s), "
            "%(ops)s opération(s).",
            of=affaire.display_name,
            nb=len(enfants),
            series=len(series),
            ops=len(affaire.workorder_ids),
        ))
        return affaire
