# -*- coding: utf-8 -*-
"""Ligne Chantier, cote IMPORT : ce que le fichier impose aux menuiseries.

LE CHANTIER FABRIQUE L'AFFAIRE D'UN BLOC. Ce module ne fait plus que deux
choses, et c'est volontaire :

* **il desarme les menuiseries.** Leur article perd ses routes — plus de
  « Fabriquer », plus de MTO —, sa nomenclature est archivee et son suivi au
  numero de serie retire. Rien ne part a la confirmation. Elles se vendent,
  s'expedient et se facturent, et c'est tout ce qu'on leur demande ;

* **il garde leur nomenclature comme SOURCE.** Elle est ecrite comme en
  Diffus — « <ref> », « <ref>-DEB », « <ref>-QUI » — puis archivee : elle ne
  fabrique rien, mais elle reste la seule trace Odoo de ce qu'une menuiserie
  demande. C'est d'elle que les kits de l'affaire se nourrissent.

CE QUI FABRIQUE EST ECRIT AILLEURS. Les trois articles de l'affaire — le
produit « <commande>_AFF », le KIT Debit « <commande>_AFF-DEB » et le KIT
Assemblage « <commande>_AFF-ASM » — et leurs nomenclatures sont le travail de
sale.order._fma_sync_affaire_chantier(), dans
fma_lot_fabrication/models/fma_affaire_chantier.py.

POURQUOI LA-BAS ET PAS ICI. Parce que l'agregation ne lit plus le fichier
LOGIKAL mais les donnees Odoo : les nomenclatures des menuiseries et le
besoin matiere du lot. Elle peut donc tourner HORS IMPORT — c'est ce qui
rend le bouton « Recalculer l'affaire » possible, et ce qui permet aux deux
OF de suivre la nomenclature de leur kit quand on la corrige a la main.

Les quantites et les temps y sont cumules PAR EXEMPLAIRE : une menuiserie
presente trois fois dans l'affaire compte trois fois.
"""
import logging

from odoo import models
from odoo.addons.sqlite_connector import noms_articles

_logger = logging.getLogger(__name__)

#: Routes de fabrication, qu'une menuiserie de Chantier ne doit plus porter.
ROUTES_FABRICATION = (
    "mrp.route_warehouse0_manufacture",
    "stock.route_warehouse0_mto",
)

#: La route d'achat. Une menuiserie ne s'achete pas davantage qu'elle ne se
#: fabrique : si quelqu'un l'a posee a la main, elle part avec les autres.
ROUTE_ACHAT = "purchase_stock.route_warehouse0_buy"


class FmaPricerEngineChantier(models.AbstractModel):
    _inherit = "fma.pricer.engine"

    # ------------------------------------------------------------------
    # Aiguillage
    # ------------------------------------------------------------------
    def apply(self, order, quotation):
        """Pose l'affaire apres l'import, quand la commande est Chantier.

        APRES ET NON PENDANT. Les nomenclatures de l'affaire s'ecrivent
        d'apres ce qui est en base : les nomenclatures des menuiseries, que
        le super vient d'ecrire puis d'archiver, et le besoin matiere du lot,
        que _sync_lot vient de poser. Les deux doivent exister.

        APPELEE DANS LES DEUX CAS, Chantier ou non, et c'est voulu : la
        methode fait elle-meme le tri. Une commande repassee en Diffus doit
        PERDRE sa ligne d'affaire, et c'est le seul endroit ou on s'en
        apercoit — un filtre pose ici laissait la ligne et ses kits derriere
        elle, a tirer des ordres que plus rien ne justifiait.

        LES MANQUES REMONTENT PAR LE CHEMIN NORMAL, celui du Diffus :
        _sync_manufactured_product ecrit desormais les nomenclatures des
        menuiseries en Chantier aussi, et rend donc ses manques — article
        introuvable, poste de charge inconnu, besoin de debit illisible —
        avec le bon article et le bon site. On ne les recalcule plus a part :
        on le faisait avec un article arbitraire, donc avec les mauvais
        postes de charge.
        """
        lots = super().apply(order, quotation)
        order._fma_sync_affaire_chantier()
        return lots

    def _sync_sale_lines(self, order, quotation):
        """Marque le passage comme Chantier, pour les positions.

        _sync_manufactured_product est appelee position par position et ne
        recoit pas la commande : c'est ici, ou on l'a, que la ligne de
        production se transmet.
        """
        if order.fma_ligne_production != "chantier":
            return super()._sync_sale_lines(order, quotation)
        moteur = self.with_context(fma_chantier=True)
        return super(
            FmaPricerEngineChantier, moteur
        )._sync_sale_lines(order, quotation)

    def _sync_manufactured_product(self, product, pivot_line, unchanged=False):
        """En Chantier, la menuiserie GARDE sa nomenclature, mais archivee.

        ON L'ECRIT, PUIS ON L'ARCHIVE, et l'ordre est tout :

        * on l'ecrit, parce que c'est la SEULE trace Odoo de ce qu'une
          menuiserie demande. Les kits de l'affaire s'en nourrissent — le KIT
          Assemblage cumule les « <ref>-QUI » eclates, le KIT Debit reprend
          les operations des « <ref>-DEB » —, et sans elle il faudrait le
          fichier LOGIKAL pour recalculer quoi que ce soit. Le bouton
          « Recalculer l'affaire » et le recalage des OF sur les kits en
          dependent ;
        * on l'archive, parce qu'elle ne doit RIEN fabriquer : ce qui
          fabrique, c'est l'affaire. Archivee, elle ne produit plus, ne tire
          aucun approvisionnement, et reste lisible.

        AVANT, on ne l'ecrivait pas du tout : une affaire importee en
        Chantier n'avait aucune nomenclature de menuiserie, et toute reprise
        exigeait de redeposer le fichier.
        """
        if not self.env.context.get("fma_chantier"):
            return super()._sync_manufactured_product(
                product, pivot_line, unchanged=unchanged)
        manques = super()._sync_manufactured_product(
            product, pivot_line, unchanged=unchanged)
        self._chantier_rendre_vendable(product)
        return manques

    # ------------------------------------------------------------------
    # Les routes
    # ------------------------------------------------------------------
    def _chantier_routes_fabrication(self):
        """Les routes « Fabriquer » et MTO, celles qui existent."""
        routes = self.env["product.template"].browse().route_ids
        for xmlid in ROUTES_FABRICATION:
            route = self.env.ref(xmlid, raise_if_not_found=False)
            if route:
                routes |= route
            else:
                _logger.warning(
                    "Chantier : route %s introuvable.", xmlid)
        return routes

    def _chantier_routes_a_retirer(self):
        """Toutes les routes qu'une menuiserie de Chantier doit perdre.

        Les deux de fabrication, et celle d'achat : une menuiserie de
        Chantier ne declenche RIEN. Ce qui se fabrique, c'est l'affaire.
        """
        routes = self._chantier_routes_fabrication()
        achat = self.env.ref(ROUTE_ACHAT, raise_if_not_found=False)
        if achat:
            routes |= achat
        return routes

    # ------------------------------------------------------------------
    # Les menuiseries : vendues et expediees, et rien de plus
    # ------------------------------------------------------------------
    def _chantier_rendre_vendable(self, product):
        """Retire a l'article de la menuiserie tout ce qui declenche.

        ELLE DEVIENT NON STOCKEE (``is_storable = False``). C'est le point
        qui manquait : tant qu'elle restait stockable, sa livraison attendait
        un stock que PLUS RIEN ne produisait — ses routes retirees, sa
        nomenclature archivee, aucun OF ne la fabrique. Le bon de livraison
        restait en attente pour toujours. Non stockee, elle est toujours
        disponible : le bon est pret des la confirmation, et il se valide
        comme en Diffus. Ce qui garantit qu'on n'expedie pas trop tot, c'est
        le garde-fou de ``stock.picking.button_validate``, qui exige l'OF
        d'assemblage termine — pas un stock qui ne viendra jamais.

        Les nomenclatures existantes sont ARCHIVEES, pas supprimees : une
        affaire importee en Diffus puis passee en Chantier en a deja, et une
        suppression emporterait les OF qui s'y rattachent. Archivees, elles
        ne produisent plus et restent lisibles.
        """
        tmpl = product.product_tmpl_id.sudo()
        vals = {"is_storable": False, "purchase_ok": False}
        restantes = tmpl.route_ids - self._chantier_routes_a_retirer()
        if restantes != tmpl.route_ids:
            vals["route_ids"] = [(6, 0, restantes.ids)]
        tmpl.write(vals)

        # LES TROIS NOMENCLATURES, pas seulement celle de la menuiserie.
        # On n'archivait que « <ref> » ; « <ref>-DEB » et « <ref>-QUI »
        # restaient actives, soit deux nomenclatures par ligne que plus rien
        # ne fabrique — 44 sur une affaire de 22 menuiseries. Elles polluaient
        # la liste et, actives, restaient visibles de _bom_find.
        modeles = tmpl | self._chantier_semi_finis(product).product_tmpl_id
        boms = self.env["mrp.bom"].sudo().search(
            [("product_tmpl_id", "in", modeles.ids), ("active", "=", True)])
        if boms:
            boms.write({"active": False})
            _logger.info(
                "Chantier : %s nomenclature(s) de %s archivée(s) — l'affaire "
                "porte désormais la fabrication.",
                len(boms), product.default_code)

        self._chantier_retirer_le_suivi(tmpl)

    def _chantier_semi_finis(self, product):
        """L'ensemble debite et le kit quincaillerie d'une menuiserie.

        Resolus par leur reference — « <ref>-DEB », « <ref>-QUI » —, comme
        _ensure_semi_fini les ecrit, et CONFIRMES par fma_semi_fini. Ce
        second filtre n'est pas un ornement : il interdit d'archiver par
        accident la nomenclature d'un article ordinaire qui porterait la
        meme reference. On n'archive que ce qui est ne de cette menuiserie.
        """
        base = (product.default_code or product.name or "").strip()
        if not base:
            return self.env["product.product"]
        codes = ["%s-%s" % (base, suffixe)
                 for suffixe in noms_articles.SEMI_FINIS]
        return self.env["product.product"].sudo().with_context(
            active_test=False).search(
                [("default_code", "in", codes),
                 ("fma_semi_fini", "!=", False)])

    def _chantier_retirer_le_suivi(self, tmpl):
        """Plus de numero de serie sur une menuiserie de Chantier.

        LE SUIVI AU NUMERO DE SERIE EST FAIT POUR LE DIFFUS, ou l'atelier
        declare menuiserie par menuiserie : une ligne de quatre donne un OF
        de quatre, et sans suivi, declarer la premiere obligerait a creer un
        reliquat de trois. Chaque exemplaire garde ainsi son identite, son
        etiquette et son casier, jusqu'au SAV. C'est sqlite_connector qui le
        pose a la creation de l'article, sans savoir sur quelle ligne de
        production l'affaire tombera.

        LE CHANTIER DECLARE L'AFFAIRE D'UN BLOC : deux ordres, un debit et un
        assemblage, et plus personne pour scanner un exemplaire. Les numeros
        n'etaient donc lus par rien -- et Odoo en exigeait pourtant un par
        menuiserie a la cloture de l'OF d'affaire, puisque ses co-produits
        sont suivis. Autant de numeros poses, et autant d'etiquettes
        imprimees, pour personne.

        ODOO PEUT REFUSER, quand des exemplaires numerotes sont deja en
        stock. L'import ne s'arrete pas pour autant : c'est note au journal,
        l'article garde son suivi, et le lot posera ses numeros comme avant
        -- il ne le fait que pour les articles qui en reclament. Deux
        etiquettes sortiront quand meme : elles ne dependent plus des
        numeros.
        """
        if tmpl.tracking == "none":
            return
        try:
            with self.env.cr.savepoint():
                tmpl.write({"tracking": "none"})
        except Exception:  # noqa: BLE001 — l'import ne tombe pas pour ca
            _logger.warning(
                "Chantier : le suivi au numéro de série de %s n'a pas pu "
                "être retiré — des exemplaires numérotés sont probablement "
                "déjà en stock. L'OF d'affaire les numérotera comme avant.",
                tmpl.default_code or tmpl.name, exc_info=True)
        else:
            _logger.info(
                "Chantier : %s n'est plus suivi au numéro de série — "
                "l'affaire se déclare d'un bloc.",
                tmpl.default_code or tmpl.name)

    # ------------------------------------------------------------------
    # L'article de l'affaire
    # ------------------------------------------------------------------