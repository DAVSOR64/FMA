# -*- coding: utf-8 -*-
"""Ligne Chantier : l'affaire est le produit fabrique, pas la menuiserie.

LE DIFFUS fabrique menuiserie par menuiserie. Chaque ligne de devis porte un
article fabrique MTO et sa nomenclature ; la confirmation en tire un OF par
menuiserie, et le lot les regroupe.

LE CHANTIER fabrique l'affaire d'un bloc. Une seule chose est fabriquee, et
c'est l'affaire :

* **les lignes de menuiseries ne declenchent plus rien.** Leur article perd
  ses routes -- plus de « Fabriquer », plus de MTO -- et sa nomenclature est
  archivee. Rien ne part a la confirmation. Elles se vendent, s'expedient et
  se facturent, et c'est tout ce qu'on leur demande.

  L'article reste STOCKABLE -- c'est l'OF d'affaire qui produira ces
  menuiseries en co-produits, et le stock doit pouvoir les porter --, mais il
  N'EST PLUS SUIVI AU NUMERO DE SERIE : cf. _chantier_retirer_le_suivi ;

* **une ligne porte l'affaire** : article fabrique MTO, quantite 1, prix de
  vente 0. C'est elle qui tire tout -- une nomenclature unique qui porte TOUS
  les composants et TOUS les temps de l'affaire, donc deux ordres, un de
  debit et un d'assemblage. Les approvisionnements a la commande s'y
  rattachent, et il n'y a qu'un lot.

LA FORME DE LA NOMENCLATURE EST CELLE DU DIFFUS, a l'echelle de l'affaire :

    <commande>_AFF       l'affaire : l'ensemble debite, le kit quincaillerie,
                         les vitrages, et les temps hors debit ;
    <commande>_AFF-DEB   l'ensemble debite : les temps de debit, et le besoin
                         en longueur. Ses BARRES viennent du besoin matiere
                         du lot, jamais d'ici -- l'OF de debit a bom_id=False
                         et consomme celui-la ;
    <commande>_AFF-QUI   le kit quincaillerie, en phantom.

C'est volontaire : le lot sait deja generer un OF de debit a partir d'un
article marque ``fma_semi_fini = "debit"``, et un OF d'assemblage pour ce qui
reste. Rien a lui apprendre.

Les quantites et les temps sont cumules PAR EXEMPLAIRE : une menuiserie
presente trois fois dans l'affaire compte trois fois.
"""
import logging

from odoo import _, models

from .pricer_engine import OPERATIONS_DEBIT

_logger = logging.getLogger(__name__)

#: Suffixe de l'article qui porte l'affaire : « A26-11-10613_AFF ».
SUFFIXE_AFFAIRE = "_AFF"

#: Routes qu'une menuiserie de Chantier ne doit plus porter, et que l'article
#: de l'affaire doit porter.
ROUTES_FABRICATION = (
    "mrp.route_warehouse0_manufacture",
    "stock.route_warehouse0_mto",
)


class FmaPricerEngineChantier(models.AbstractModel):
    _inherit = "fma.pricer.engine"

    # ------------------------------------------------------------------
    # Aiguillage
    # ------------------------------------------------------------------
    def apply(self, order, quotation):
        """Pose l'affaire apres l'import, quand la commande est Chantier.

        Apres et non pendant : la ligne de production est ecrite par le super
        d'apres le fichier, et le lot doit exister pour qu'un manque de
        l'affaire puisse s'inscrire sur celui qui le subira.
        """
        lots = super().apply(order, quotation)
        if order.fma_ligne_production != "chantier":
            return lots

        # LE MEME CONTEXTE QUE LES POSITIONS, et c'est essentiel : le site
        # departage les postes de charge homonymes, et les longueurs de barre
        # permettent seules d'exprimer un besoin de debit. Sans eux,
        # l'affaire partirait sur le mauvais atelier et sans son debit, sans
        # qu'aucune erreur ne le dise.
        moteur = self.with_context(**self._contexte_import(order, quotation))
        manques = moteur._chantier_sync_affaire(order, quotation)
        if manques:
            self._chantier_dire_les_manques(order, lots, manques)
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
        """En Chantier, la menuiserie ne fabrique plus rien."""
        if not self.env.context.get("fma_chantier"):
            return super()._sync_manufactured_product(
                product, pivot_line, unchanged=unchanged)
        self._chantier_rendre_vendable(product)
        return []

    def _chantier_dire_les_manques(self, order, lots, manques):
        """Inscrit les manques de l'affaire sur le lot, et sur le fil.

        UN SEUL LOT EN CHANTIER (cf. _reunir_lots_chantier) : le manque va
        sur lui, la ou le metier le lit avant de generer les OF. Sur le fil
        de la commande aussi : la nomenclature de l'affaire est la seule
        chose que l'import ecrit hors du lot.
        """
        lot = lots.sorted("id")[:1]
        if lot:
            ajout = "\n".join("- %s" % m for m in manques)
            lot.import_issues = "\n".join(
                p for p in (lot.import_issues or "", ajout) if p)
        order.message_post(body=_(
            "Import pricer — nomenclature de l'affaire incomplète :"
            "<br/><pre>%s</pre>", "\n".join(manques)))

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

    # ------------------------------------------------------------------
    # Les menuiseries : vendables, et rien de plus
    # ------------------------------------------------------------------
    def _chantier_rendre_vendable(self, product):
        """Retire a l'article de la menuiserie tout ce qui declenche.

        Les nomenclatures existantes sont ARCHIVEES, pas supprimees : une
        affaire importee en Diffus puis passee en Chantier en a deja, et une
        suppression emporterait les OF qui s'y rattachent. Archivees, elles
        ne produisent plus et restent lisibles.
        """
        tmpl = product.product_tmpl_id.sudo()
        vals = {"is_storable": True, "purchase_ok": False}
        restantes = tmpl.route_ids - self._chantier_routes_fabrication()
        if restantes != tmpl.route_ids:
            vals["route_ids"] = [(6, 0, restantes.ids)]
        tmpl.write(vals)

        boms = self.env["mrp.bom"].sudo().search(
            [("product_tmpl_id", "=", tmpl.id), ("active", "=", True)])
        if boms:
            boms.write({"active": False})
            _logger.info(
                "Chantier : nomenclature(s) de %s archivée(s) — l'affaire "
                "porte désormais la fabrication.", product.default_code)

        self._chantier_retirer_le_suivi(tmpl)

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
    def _chantier_article_affaire(self, order):
        """« <commande>_AFF », l'article fabrique de l'affaire.

        Stockable, « Fabriquer » et MTO : c'est ce triplet qui fait tirer les
        deux ordres et tous les approvisionnements par la confirmation de la
        commande.
        """
        reference = "%s%s" % (order.name or "", SUFFIXE_AFFAIRE)
        Product = self.env["product.product"].sudo()
        article = Product.search([("default_code", "=", reference)], limit=1)
        if not article:
            modele = self._chantier_modele_article(order)
            article = Product.create({
                "name": _("Affaire — %s", order.name or ""),
                "default_code": reference,
                "type": "consu",
                "is_storable": True,
                "purchase_ok": False,
                "sale_ok": True,
                "list_price": 0.0,
                "uom_id": modele["uom_id"],
                "categ_id": modele["categ_id"],
                "company_id": False,
            })
        self._chantier_rendre_fabricable(article)
        return article

    def _chantier_modele_article(self, order):
        """Unite et categorie de l'article d'affaire, prises sur une menuiserie.

        Les prendre sur ce que l'affaire fabrique la garde dans la meme
        famille comptable. A defaut — aucune ligne encore posee —, l'unite
        « Unité » et la categorie par defaut.
        """
        menuiseries = order.order_line.product_id.filtered("is_storable")
        if menuiseries:
            modele = menuiseries.sorted("id")[0]
            return {"uom_id": modele.uom_id.id, "categ_id": modele.categ_id.id}
        unite = self.env.ref("uom.product_uom_unit", raise_if_not_found=False)
        categorie = self.env.ref(
            "product.product_category_all", raise_if_not_found=False)
        return {
            "uom_id": unite.id if unite else False,
            "categ_id": categorie.id if categorie else False,
        }

    def _chantier_rendre_fabricable(self, article):
        """Pose « Fabriquer » + MTO, et le prix de vente 0.

        Le prix est remis a 0 a chaque import : l'affaire n'est pas ce que le
        client achete — il paye les menuiseries. Un prix pose a la main sur
        cet article doublerait le devis.
        """
        tmpl = article.product_tmpl_id.sudo()
        routes = tmpl.route_ids | self._chantier_routes_fabrication()
        vals = {"is_storable": True, "purchase_ok": False}
        if routes != tmpl.route_ids:
            vals["route_ids"] = [(6, 0, routes.ids)]
        if tmpl.list_price:
            vals["list_price"] = 0.0
        tmpl.write(vals)

    # ------------------------------------------------------------------
    # La nomenclature de l'affaire
    # ------------------------------------------------------------------
    def _chantier_sync_affaire(self, order, quotation):
        """Article, nomenclature et ligne de devis de l'affaire.

        Rend la liste des manques.
        """
        lignes_pivot = [
            ligne for ligne in quotation.sale_lines()
            if ligne.menuiserie.is_manufactured and ligne.qty
        ]
        if not lignes_pivot:
            return []

        article = self._chantier_article_affaire(order)
        manques = self._chantier_sync_bom_affaire(
            article, order, lignes_pivot)
        self._chantier_ligne_de_devis(order, article)
        return manques

    def _chantier_sync_bom_affaire(self, article, order, lignes_pivot):
        """La nomenclature unique de l'affaire, en quantite a fabriquer 1.

        Meme forme que celle d'une menuiserie : l'ensemble debite, le kit
        quincaillerie et les vitrages en composants, les temps hors debit en
        operations. Tout est cumule sur l'affaire entiere.
        """
        debit = self._semi_fini(article, "DEB", "debit")
        kit = self._semi_fini(article, "QUI", "quincaillerie")

        # CE QUE LA COMMANDE VEND N'EST PAS UN COMPOSANT. La resolution d'un
        # vitrage cherche par x_studio_position, champ que porte AUSSI
        # l'article d'une menuiserie : elle peut retomber sur lui. Dans le
        # Diffus, la garde « un composant n'est pas l'article compose »
        # l'attrapait ; ici l'article compose est l'affaire, et elle ne voit
        # plus rien. On ecarte donc explicitement ce que la commande vend.
        vendus = set(order.order_line.product_id.ids)

        vitrages, quincaillerie = {}, {}
        temps_assemblage, temps_debit, besoin_debit = {}, {}, {}
        manques = []

        def noter(nouveaux):
            manques.extend(m for m in nouveaux if m and m not in manques)

        for pivot_line in lignes_pivot:
            men = pivot_line.menuiserie
            nombre = pivot_line.qty or 1.0

            verres, quinc, issues = self._resoudre_composants(men, article)
            noter(issues)
            for item, qty in verres:
                if item.id in vendus:
                    noter([_(
                        "menuiserie %(ref)s : un composant retombe sur "
                        "« %(article)s », que la commande vend. Il est "
                        "écarté de la nomenclature de l'affaire.",
                        ref=men.ref, article=item.display_name)])
                    continue
                vitrages[item] = vitrages.get(item, 0.0) + qty * nombre
            for item, qty, uom in quinc:
                if item.id in vendus:
                    continue
                cle = (item, uom)
                quincaillerie[cle] = quincaillerie.get(cle, 0.0) + qty * nombre

            noter(self._chantier_cumuler_temps(
                temps_assemblage, men, article, nombre, debit=False))
            noter(self._chantier_cumuler_temps(
                temps_debit, men, debit, nombre, debit=True))
            noter(self._chantier_cumuler_debit(besoin_debit, men, nombre))

        # LE KIT ET L'ENSEMBLE DEBITE D'ABORD : la nomenclature de l'affaire
        # les cite, ils doivent porter leur contenu.
        self._sync_quincaillerie_bom(
            kit,
            [(item, qty, uom) for (item, uom), qty in quincaillerie.items()])
        self._code_bom_semi_fini(kit, "QUI", order.name or "")
        self._chantier_ecrire_bom(
            debit, self._chantier_lignes_debit(besoin_debit), temps_debit)
        self._code_bom_semi_fini(debit, "DEB", order.name or "")

        composants = [(debit, 1.0), (kit, 1.0)]
        composants += sorted(vitrages.items(), key=lambda c: c[0].id)
        lignes = [
            (0, 0, {
                "product_id": item.id,
                "product_qty": qty,
                "product_uom_id": item.uom_id.id,
            })
            for item, qty in composants if qty
        ]
        self._chantier_ecrire_bom(
            article, lignes, temps_assemblage, code=order.name or "")
        return manques

    def _chantier_cumuler_temps(self, cumul, men, product, nombre, debit=False):
        """Cumule les temps d'une menuiserie par poste. Rend les manques.

        La cle est (sequence, nom, poste) : deux menuiseries montees sur le
        meme poste donnent UNE operation, dont les minutes s'additionnent.
        L'atelier declare ainsi deux ordres de travail, pas deux cents.
        """
        if debit:
            operations, manques = self._bom_operations(
                men, product, keep=OPERATIONS_DEBIT)
        else:
            operations, manques = self._bom_operations(
                men, product, skip=OPERATIONS_DEBIT)
        for _cmd, _id, valeurs in operations:
            cle = (valeurs["sequence"], valeurs["name"],
                   valeurs["workcenter_id"])
            minutes = (valeurs["time_cycle_manual"] or 0.0) * nombre
            cumul[cle] = cumul.get(cle, 0.0) + minutes
        return manques

    def _chantier_cumuler_debit(self, cumul, men, nombre):
        """Cumule le besoin de debit d'une menuiserie. Rend les manques.

        Encadre comme _sync_debit_bom : une exception sur le besoin de debit
        n'arrete pas l'import. Le principe du module est qu'un manque se dit
        et se corrige.
        """
        try:
            lignes, manques = self._lignes_debit(men)
        except Exception as erreur:  # noqa: BLE001 — trace, pas de blocage
            _logger.exception("Chantier : besoin de debit de %s", men.ref)
            return [_(
                "menuiserie %(ref)s : le besoin de débit n'a pas pu être "
                "repris (%(erreur)s)", ref=men.ref, erreur=erreur)]
        for _cmd, _id, valeurs in lignes:
            cle = (valeurs["product_id"], valeurs["product_uom_id"])
            cumul[cle] = cumul.get(cle, 0.0) + valeurs["product_qty"] * nombre
        return list(manques)

    def _chantier_lignes_debit(self, besoin):
        """{(article, uom): quantite} -> lignes de nomenclature."""
        return [
            (0, 0, {
                "product_id": produit,
                "product_qty": quantite,
                "product_uom_id": uom,
            })
            for (produit, uom), quantite in sorted(besoin.items())
            if quantite
        ]

    def _chantier_ecrire_bom(self, article, lignes, temps, code=None):
        """Ecrit (ou reecrit) la nomenclature d'un article de l'affaire.

        En quantite a fabriquer 1 : l'affaire se fabrique une fois, et tout
        ce qu'elle demande est deja cumule dans ses lignes.
        """
        operations = [
            (0, 0, {
                "name": nom,
                "workcenter_id": poste,
                "sequence": sequence,
                "time_cycle_manual": minutes,
            })
            for (sequence, nom, poste), minutes in sorted(temps.items())
        ]
        if not lignes and not operations:
            return
        Bom = self.env["mrp.bom"].sudo()
        bom = Bom.search([
            ("product_tmpl_id", "=", article.product_tmpl_id.id),
            ("type", "=", "normal"),
        ], limit=1)
        vals = {
            "product_tmpl_id": article.product_tmpl_id.id,
            "product_id": article.id,
            "type": "normal",
            "product_qty": 1.0,
            "product_uom_id": article.uom_id.id,
            "operation_ids": [(5, 0, 0)] + operations,
            "bom_line_ids": [(5, 0, 0)] + lignes,
        }
        if code is not None:
            vals["code"] = code
        if bom:
            bom.write(vals)
        else:
            Bom.create(vals)

    # ------------------------------------------------------------------
    # La ligne de devis de l'affaire
    # ------------------------------------------------------------------
    def _chantier_ligne_de_devis(self, order, article):
        """Une ligne, quantite 1, prix 0, en bas du devis.

        Elle n'est pas commerciale : elle est ce qui fabrique. Son prix est 0
        parce que le client paye les menuiseries ; la facturer doublerait le
        devis. Quantite et prix sont remis en place a chaque import, qu'une
        liste de prix ou une saisie a la main les ait changes.
        """
        ligne = order.order_line.filtered(
            lambda l: l.product_id == article)[:1]
        if ligne:
            vals = {}
            if ligne.product_uom_qty != 1.0:
                vals["product_uom_qty"] = 1.0
            if ligne.price_unit:
                vals["price_unit"] = 0.0
            if vals:
                ligne.write(vals)
            return ligne
        sequence = max(order.order_line.mapped("sequence") or [0]) + 10
        return self.env["sale.order.line"].create({
            "order_id": order.id,
            "product_id": article.id,
            "name": _("Fabrication de l'affaire %s", order.name or ""),
            "product_uom_qty": 1.0,
            "price_unit": 0.0,
            "sequence": sequence,
        })
