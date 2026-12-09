# -*- coding: utf-8 -*-
"""Ligne Chantier : un OF de debit et UN OF d'assemblage par affaire.

Le Diffus fabrique menuiserie par menuiserie : un ordre d'assemblage par
exemplaire, chacun avec son numero de serie. Le Chantier fabrique l'affaire
d'un bloc. L'atelier ne declare que deux ordres — le debit, deja unique par
lot, et un assemblage pour toute l'affaire —, et le lot de production est
envoye en une fois.

CE QUI FABRIQUE, C'EST L'AFFAIRE. Les lignes de menuiseries du devis se
vendent, s'expedient et se facturent, mais ne declenchent plus rien : elles
n'ont ni route ni nomenclature active. Une ligne a part porte l'affaire —
« <commande>_AFF », fabriquee en MTO, quantite 1, prix 0 — avec UNE
nomenclature qui cumule tous ses composants et tous ses temps. C'est elle
qui tire les deux ordres et tous les approvisionnements. L'import l'ecrit :
cf. fma_pricer_import/models/pricer_chantier.py.

CE QUE LE LOT FAIT ICI, en consequence :

* l'OF de DEBIT sort « <commande>_AFF-DEB » en sous-produit, et non un
  ensemble debite par menuiserie : c'est ce seul article que la nomenclature
  de l'affaire consomme ;
* l'OF d'ASSEMBLAGE est celui de l'affaire. Le MTO le cree a la
  confirmation de la commande ; le lot l'ADOPTE, ou le cree s'il manque. Il
  n'en genere plus un par menuiserie — ils naissaient sans nomenclature
  depuis que les menuiseries n'en ont plus, donc vides ;
* les menuiseries sortent de cet ordre en CO-PRODUITS. Tout le cout va a
  elles : l'article de l'affaire n'est pas ce que le client achete.

PLUS DE NUMERO DE SERIE SUR UNE AFFAIRE CHANTIER. Le suivi a l'exemplaire
sert au Diffus, ou l'atelier declare menuiserie par menuiserie et ou chacune
porte son etiquette et son casier. Ici, deux ordres se declarent et deux
etiquettes sortent — le debit, l'assemblage —, et les numeros n'etaient lus
par rien. L'import retire donc le suivi aux articles des menuiseries
(cf. fma_pricer_import/models/pricer_chantier.py), et plus aucun numero
n'est pose. Ce qui suit ne joue que pour les affaires dont les articles sont
restes suivis — un refus d'Odoo, des exemplaires deja en stock : Odoo exige
alors un numero par exemplaire a la cloture, et il faut bien le lui donner.

L'ABSORPTION RESTE, POUR LES AFFAIRES DEJA EN ROUTE. Les affaires importees
avant cette bascule ont un OF par menuiserie, porteur de sa nomenclature :
le lot les vide dans l'ordre d'affaire au lieu de les laisser a part. Sur
une affaire importee depuis, elle ne trouve plus rien a absorber — il ne
naitra plus d'ordre par menuiserie.
"""
import logging

from odoo import Command, _, api, fields, models
from odoo.tools import float_is_zero

from .fma_lot_fabrication import date_start_fname, uom_fname

_logger = logging.getLogger(__name__)

#: « <commande>_AFF » : la reference de l'article que l'affaire fabrique.
#: La convention est celle de l'import (pricer_chantier.SUFFIXE_AFFAIRE).
#: Ce module ne peut pas l'importer — c'est le pricer qui depend de lui, et
#: non l'inverse —, d'ou le suffixe redit ici, comme « _DEB » et « _ASM » le
#: sont deja ailleurs.
SUFFIXE_AFFAIRE = "_AFF"


class MrpProduction(models.Model):
    _inherit = "mrp.production"

    fma_of_affaire = fields.Boolean(
        string="OF d'affaire (Chantier)",
        copy=False,
        index=True,
        readonly=True,
        help="Ordre d'assemblage unique d'une affaire de la ligne Chantier. "
        "Les menuiseries en sortent en co-produits. Une seule etiquette en "
        "sort : l'affaire se declare d'un bloc.",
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
        "co-produits, quand les articles des menuiseries sont restes suivis "
        "a l'exemplaire. Odoo les exige a la cloture ; les etiquettes, "
        "elles, ne s'y appuient plus — une affaire sort deux etiquettes, "
        "le debit et l'assemblage.",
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

    def _fma_ajouter_coproduit(self, product, qty, cost_share=0.0):
        """Ajoute une menuiserie en co-produit de l'OF d'affaire.

        Elle sort au STOCK, et non en Pre-Fab : contrairement a un ensemble
        debite, qui attend l'assemblage au pied du banc, une menuiserie finie
        part en expedition. C'est ce qui distingue cette methode de
        _add_debit_byproduct, dont elle reprend tout le reste.

        Un co-produit deja present est rendu tel quel : ni sa quantite ni sa
        part de cout ne sont reecrites. « Generer les OF » se relance apres
        chaque ajout au lot.
        """
        self.ensure_one()
        if not product or not qty:
            return self.env["stock.move"]
        deja = self.move_finished_ids.filtered(
            lambda m: m.product_id == product and m.state != "cancel")
        if deja:
            return deja
        vals = self._get_move_finished_values(
            product.id, qty, product.uom_id.id)
        vals["cost_share"] = cost_share or 0.0
        # Un co-produit ne reprend pas la destination de l'article de
        # l'ordre : rien n'attend « _AFF », tout attend les menuiseries.
        vals["move_dest_ids"] = []
        if self.origin:
            vals["origin"] = self.origin
        return self.env["stock.move"].create(vals)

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
        """Annule des OF que le lot a cesse de reconnaitre.

        Deux cas : ceux dont l'absorption a deplace tous les mouvements, et
        ceux qui font doublon avec l'ordre d'affaire — celui-ci fabrique
        deja leurs menuiseries, en co-produits.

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
    # L'affaire : son article, sa nomenclature, son ensemble debite
    # ------------------------------------------------------------------
    def _chantier_commande(self):
        """La commande de l'affaire. Une seule en Chantier, par construction.

        L'import reunit toutes les phases d'une affaire Chantier en UN lot
        (cf. _reunir_lots_chantier) : il n'y a donc qu'une commande, et c'est
        elle qui nomme l'article de l'affaire.
        """
        self.ensure_one()
        return self.sale_order_ids.sorted("id")[:1]

    def _chantier_article_affaire(self):
        """« <commande>_AFF », ou un recordset vide s'il n'existe pas.

        On ne le cree pas ici : c'est l'import qui l'ecrit, avec sa
        nomenclature et sa ligne de devis. Un lot qui ne le trouve pas est un
        lot dont l'affaire n'a pas ete importee en Chantier, et le dire vaut
        mieux que fabriquer un article vide.
        """
        self.ensure_one()
        commande = self._chantier_commande()
        if not commande or not commande.name:
            return self.env["product.product"]
        return self.env["product.product"].search(
            [("default_code", "=", "%s%s" % (commande.name, SUFFIXE_AFFAIRE))],
            limit=1)

    def _chantier_bom_affaire(self, article=None):
        """La nomenclature de l'affaire, celle que l'import a ecrite."""
        self.ensure_one()
        article = article or self._chantier_article_affaire()
        if not article:
            return self.env["mrp.bom"]
        return self.env["mrp.bom"]._bom_find(
            article, company_id=self.company_id.id, bom_type="normal"
        ).get(article) or self.env["mrp.bom"]

    def _chantier_ensemble_debite(self):
        """« <commande>_AFF-DEB », l'unique ensemble debite de l'affaire.

        LU SUR LA NOMENCLATURE, et non reconstruit a partir du suffixe : on
        prend le composant que l'import a marque « debit » (fma_semi_fini).
        C'est ce marqueur, et non la reference, qui dit la nature d'un
        semi-fini — un renommage a la main ne doit pas casser le debit.
        """
        self.ensure_one()
        bom = self._chantier_bom_affaire()
        if not bom:
            return self.env["product.product"]
        debits = bom.bom_line_ids.product_id.filtered(
            lambda p: p.fma_semi_fini == "debit")
        return debits.sorted("id")[:1]

    def _sous_produits_debit(self):
        """En Chantier, l'OF de debit ne sort qu'un ensemble : celui de l'affaire.

        Le Diffus en sort un par repere — les barres sont mutualisees, les
        coupes ne le sont pas. En Chantier, la nomenclature de l'affaire ne
        cite qu'un seul ensemble debite, qui porte tout son besoin en
        longueur : c'est lui que l'assemblage viendra consommer. Sortir les
        ensembles des menuiseries a la place laisserait l'assemblage
        reclamer un article que rien ne produit — donc une rupture, ou un
        achat.
        """
        if not self._est_chantier():
            return super()._sous_produits_debit()
        debit = self._chantier_ensemble_debite()
        if not debit:
            # Sans ensemble debite d'affaire, mieux vaut la forme du Diffus
            # que pas de sous-produit du tout : les coupes sortent au moins
            # du stock de l'atelier. Le fil du lot le dit a la generation.
            return super()._sous_produits_debit()
        return {debit: 1.0}

    def _poser_operations_debit(self, production):
        """En Chantier, la gamme de debit est celle de l'affaire.

        Le Diffus cumule les gammes des ensembles debites de chaque
        menuiserie, temps unitaire fois quantite : aucune nomenclature ne les
        additionne. En Chantier, l'import a DEJA fait la somme sur la
        nomenclature de « _AFF-DEB », pour l'affaire entiere et en quantite
        1 : il n'y a plus rien a multiplier, et chercher la gamme sur les
        ensembles des menuiseries ne trouvait rien — elles n'ont plus de
        nomenclature. L'OF de debit sortait donc sans aucune operation, donc
        sans charge au planning.
        """
        if not self._est_chantier():
            return super()._poser_operations_debit(production)
        debit = self._chantier_ensemble_debite()
        bom = self.env["mrp.bom"]._bom_find(
            debit, company_id=self.company_id.id, bom_type="normal"
        ).get(debit) if debit else None
        if not bom:
            return super()._poser_operations_debit(production)

        Workorder = self.env["mrp.workorder"]
        ordres = Workorder.browse()
        for operation in bom.operation_ids.sorted("sequence"):
            minutes = operation.time_cycle_manual or 0.0
            if not operation.workcenter_id or minutes <= 0:
                continue
            ordres |= Workorder.create({
                "name": operation.name,
                "production_id": production.id,
                "workcenter_id": operation.workcenter_id.id,
                "duration_expected": minutes,
                "sequence": operation.sequence,
            })
        return ordres

    # ------------------------------------------------------------------
    # L'OF d'assemblage de l'affaire
    # ------------------------------------------------------------------
    def _chantier_ordre_assemblage(self):
        """L'ordre d'assemblage unique de l'affaire. Adopte, ou cree.

        DEUX CHEMINS MENENT A CET ORDRE, ET IL N'EN FAUT QU'UN. L'article de
        l'affaire est en MTO : la confirmation de la commande le fait naitre
        tout seul, avec sa nomenclature et sa gamme. Mais rien ne garantit
        qu'il soit la — commande confirmee avant l'import, route retiree,
        appro lance autrement —, et le lot ne peut pas se contenter
        d'attendre. On adopte donc celui qui existe, et on le cree s'il
        manque. Jamais les deux : un second ordre consommerait une deuxieme
        fois tout le besoin de l'affaire.
        """
        self.ensure_one()
        Production = self.env["mrp.production"]
        article = self._chantier_article_affaire()
        if not article:
            self.message_post(body=_(
                "Chantier : l'article de l'affaire est introuvable. Aucun OF "
                "d'assemblage n'a ete genere — reimportez le chiffrage pour "
                "que la nomenclature de l'affaire soit ecrite."))
            return Production

        # 1. Celui du lot, s'il y est deja. Idempotence du bouton.
        deja = self.production_ids.filtered(
            lambda p: p.product_id == article and p.state != "cancel")[:1]
        if deja:
            return deja

        # 2. Celui du MTO, encore rattache a aucun lot. On ne prend que le
        #    sien : filtrer sur la commande evite d'adopter l'ordre d'une
        #    autre affaire si deux articles portaient la meme reference.
        commande = self._chantier_commande()
        libres = Production.search([
            ("product_id", "=", article.id),
            ("state", "not in", ("done", "cancel")),
            ("lot_fabrication_id", "=", False),
        ])
        if commande and "sale_line_id" in Production._fields:
            libres = libres.filtered(
                lambda p: p.sale_line_id.order_id == commande
                or (commande.name or "") in (p.origin or ""))
        elif commande:
            libres = libres.filtered(
                lambda p: (commande.name or "") in (p.origin or ""))
        adopte = libres.sorted("id")[:1]
        if adopte:
            adopte.write({
                "lot_fabrication_id": self.id,
                "lot_production_type": "assemblage",
                "fma_of_affaire": True,
            })
            self.message_post(body=_(
                "Chantier : OF d'assemblage d'affaire %(of)s adopte — cree "
                "par l'approvisionnement de la commande, il porte la "
                "nomenclature de l'affaire.", of=adopte.display_name))
            return adopte

        # 3. Personne : on le cree, avec la nomenclature de l'affaire.
        bom = self._chantier_bom_affaire(article)
        if not bom:
            self.message_post(body=_(
                "Chantier : l'article %(article)s n'a pas de nomenclature "
                "active. L'OF d'assemblage naitrait vide — rien n'a ete "
                "genere.", article=article.display_name))
            return Production
        vals = self._common_production_vals(self._get_picking_type())
        vals.update({
            "product_id": article.id,
            "product_qty": 1.0,
            uom_fname(Production): article.uom_id.id,
            "bom_id": bom.id,
            "lot_production_type": "assemblage",
            "fma_of_affaire": True,
        })
        ordre = Production.create(vals)
        self.message_post(body=_(
            "Chantier : OF d'assemblage d'affaire %(of)s genere sur la "
            "nomenclature de l'affaire — l'approvisionnement de la commande "
            "ne l'avait pas cree.", of=ordre.display_name))
        return ordre

    def _chantier_poser_menuiseries(self, ordre):
        """Pose les menuiseries en co-produits de l'OF d'affaire.

        L'ordre produit « _AFF », qui n'est rien de vendable : ce sont les
        menuiseries qui sortent de l'atelier. Elles sortent en co-produits,
        et c'est a elles que va TOUT le cout : au prorata de leur cout
        standard, a defaut de leurs quantites, comme pour le debit.

        AUCUN NUMERO DE SERIE EN TEMPS NORMAL : l'import retire le suivi aux
        articles des menuiseries de Chantier, et la boucle de numerotation
        ne trouve alors rien a numeroter. Elle ne sert plus qu'aux articles
        restes suivis — Odoo exige un numero par exemplaire a la cloture.

        Idempotent : une menuiserie deja posee n'est pas reposee, et ses
        numeros ne sont pas recrees.
        """
        self.ensure_one()
        if not ordre or ordre.state in ("done", "cancel"):
            return self.env["stock.move"]
        quantites = {}
        for ligne in self.line_ids:
            article = ligne.product_id
            if not article or float_is_zero(
                    ligne.product_qty, precision_digits=2):
                continue
            quantites[article] = quantites.get(
                article, 0.0) + ligne.product_qty
        if not quantites:
            return self.env["stock.move"]

        # Au prorata du cout standard ; a defaut des quantites, car un seul
        # cout a zero fausserait toute la repartition. Meme regle que pour
        # les ensembles debites (cf. _parts_de_cout_debit).
        poids = {article: (article.standard_price or 0.0) * qty
                 for article, qty in quantites.items()}
        if any(p <= 0 for p in poids.values()):
            poids = dict(quantites)

        poses = self.env["stock.move"]
        try:
            with self.env.cr.savepoint():
                parts = self._parts_de_cout_coproduits(poids)
                for article, qty in quantites.items():
                    poses |= ordre._fma_ajouter_coproduit(
                        article, qty, parts.get(article, 0.0))
                if ordre.state != "draft":
                    poses.filtered(
                        lambda m: m.state == "draft")._action_confirm()
        except Exception:  # noqa: BLE001 — trace, pas de blocage
            _logger.exception(
                "Co-produits de l'OF d'affaire du lot %s", self.name)
            self.message_post(body=_(
                "Chantier : OF d'affaire %(of)s — les menuiseries n'ont pas "
                "pu etre posees en co-produits. L'ordre ne sortirait rien "
                "de vendable : a reprendre avant de lancer.",
                of=ordre.display_name))
            return self.env["stock.move"]

        # Un numero de serie par exemplaire, au nommage habituel — pour les
        # seuls articles restes suivis. Ce n'est plus le cas d'une menuiserie
        # de Chantier : l'import lui a retire son suivi, puisque l'affaire se
        # declare d'un bloc et que deux etiquettes suffisent.
        series = self.env["stock.lot"]
        for move in ordre.move_finished_ids.filtered(
                lambda m: m.product_id != ordre.product_id
                and m.product_id.tracking == "serial"
                and m.state not in ("done", "cancel")):
            article = move.product_id
            nombre = int(round(move.product_uom_qty or 0))
            deja = ordre.fma_series_menuiserie_ids.filtered(
                lambda s: s.product_id == article)
            manquants = nombre - len(deja)
            if manquants >= 1:
                series |= self._numeros_de_serie(article, manquants)
        if series:
            ordre.fma_series_menuiserie_ids = [
                Command.link(s.id) for s in series]

        # Les lignes du lot pointent cet ordre : c'est par la que l'atelier
        # et le planning remontent de la menuiserie a ce qui la fabrique.
        #
        # UNE LIGNE QUI POINTE UN ORDRE ENCORE DEBOUT EST EPARGNEE. Sur une
        # affaire importee avant la bascule, cet ordre porte sa nomenclature
        # et peut avoir demarre : l'absorption passe derriere et tranche,
        # elle seule sait lequel annuler.
        self.line_ids.filtered(
            lambda l: not l.production_id
            or l.production_id.state == "cancel").production_id = ordre

        # La complexite de TOUTE l'affaire, au format habituel « A*2 B*1 ».
        # L'atelier la lit sur l'ordre ; sans elle, l'ordre d'affaire serait
        # le seul de la chaine a ne rien en dire.
        if "x_studio_niveau_de_complexite" in ordre._fields:
            ordre.x_studio_niveau_de_complexite = self._agreger_complexites(
                self.line_ids.filtered(
                    lambda l: not float_is_zero(
                        l.product_qty, precision_digits=2)))

        self.message_post(body=_(
            "Chantier : OF d'affaire %(of)s — %(nb)s menuiserie(s) en "
            "co-produits, %(series)s numero(s) de serie.",
            of=ordre.display_name, nb=len(quantites), series=len(series)))
        return poses

    def _generate_assembly_orders(self):
        """En Chantier : UN ordre, celui de l'affaire. Pas un par menuiserie.

        Un ordre par menuiserie naissait SANS NOMENCLATURE depuis que les
        menuiseries n'en ont plus — un seul composant, aucune operation,
        aucun vitrage. C'est ce qu'on a vu sur A26-12-10714. Le remplacement
        n'est pas de leur en redonner une, mais de ne plus les creer : c'est
        l'affaire qui fabrique.
        """
        if not self._est_chantier():
            return super()._generate_assembly_orders()
        ordre = self._chantier_ordre_assemblage()
        if not ordre:
            return self.env["mrp.production"]
        self._chantier_poser_menuiseries(ordre)
        return ordre

    # ------------------------------------------------------------------
    # L'absorption — les affaires importees avant la bascule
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

        # QUAND L'AFFAIRE PORTE DEJA SA NOMENCLATURE, ON N'ABSORBE PAS.
        #
        # L'absorption a ete ecrite pour une affaire dont chaque menuiserie
        # fabriquait : elle vidait leurs ordres dans une etiquette, « _ASM »,
        # qui ne portait rien par elle-meme — d'ou l'addition des quantites.
        # L'ordre d'affaire produit desormais « _AFF » en quantite 1, et sa
        # nomenclature porte TOUT le besoin : lui ajouter les quantites des
        # ordres par menuiserie multiplierait chacun de ses composants.
        #
        # Les ordres par menuiserie qui restent sont alors des doublons de ce
        # que l'affaire fabrique deja. On les annule, sauf ceux qui ont
        # demarre : on ne defait pas un travail en cours, et le fil le dit.
        article_affaire = self._chantier_article_affaire()
        if affaire and article_affaire and affaire.product_id == article_affaire:
            doublons = candidats.filtered(
                lambda p: p.state == "confirmed"
                and not p.workorder_ids.time_ids
                and not p.lot_producing_ids)
            restants = candidats - doublons
            if doublons:
                noms = ", ".join(doublons.mapped("display_name"))
                self._fma_annuler_ordres_vides(doublons)
                self.message_post(body=_(
                    "Chantier : %(liste)s annulé(s) — l'OF d'affaire "
                    "%(of)s fabrique déjà ces menuiseries, en co-produits.",
                    liste=noms, of=affaire.display_name))
            if restants:
                self.message_post(body=_(
                    "Chantier : %(liste)s déjà démarré(s), laissé(s) à part. "
                    "Ils font double emploi avec l'OF d'affaire %(of)s — à "
                    "arbitrer à la main.",
                    liste=", ".join(restants.mapped("display_name")),
                    of=affaire.display_name))
            # LES LIGNES SUIVENT. Elles pointaient l'ordre par menuiserie
            # qu'on vient d'annuler ; sans cela, l'atelier et le planning
            # remonteraient d'une menuiserie vers un ordre mort. On ne
            # touche pas a celles qui pointent un ordre encore debout.
            self.line_ids.filtered(
                lambda l: l.production_id in doublons
                or not l.production_id
                or l.production_id.state == "cancel"
            ).production_id = affaire
            return affaire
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

        # 5. Un numero de serie par menuiserie, pour les seuls articles
        #    restes suivis : Odoo en exige un a la cloture. Une affaire
        #    importee depuis le retrait du suivi n'en pose aucun, et sort
        #    deux etiquettes — le debit, l'assemblage.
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
