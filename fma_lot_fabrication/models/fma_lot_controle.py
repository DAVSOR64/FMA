# -*- coding: utf-8 -*-
"""Controle des quantites d'un lot : cinq mesures, et personne pour les oublier.

POURQUOI CE CONTROLE EXISTE. La chaine d'un lot compte quatre maillons —
barres LOGIKAL, besoin matiere, OF de debit, achats — et chacun recopie le
precedent. Un maillon qui glisse ne se voit nulle part : l'OF de debit sort
avec 10 barres quand le besoin en demande 12, les achats suivent l'OF, et le
manque se decouvre a la scie. C'est arrive en decembre 2026, et il a fallu
relire les lots un a un pour le savoir.

Ces cinq controles sont ce qu'on sait verifier sans juger. Ils ne bloquent
pas la production — un ecart peut etre voulu, un profile deja en stock n'a
rien a acheter — sauf a la confirmation d'un achat, ou l'argent part.

Toute modification de cette regle passe d'abord par
docs/pilotage/regle-barres-lot.md et par les tests des cas reels.
"""
import hashlib
import logging

from odoo import _, api, fields, models

from .fma_lot_fabrication import uom_fname

_logger = logging.getLogger(__name__)

#: Les cinq controles, dans l'ordre du document de pilotage.
CODES_CONTROLE = ("barres", "metres", "of_debit", "achats", "ordres")

#: Les deux qui engagent de l'argent : ceux-la bloquent la confirmation d'un
#: bon de commande.
CODES_ACHAT = ("of_debit", "achats")

#: Un millimetre sur des metres, un centimetre sur des barres de six : en
#: deca, c'est du bruit de conversion, pas un ecart.
TOLERANCE_M = 0.001
TOLERANCE_COUVERTURE_M = 0.01

#: Fenetre du cron : au-dela, un lot qui n'a pas bouge n'a rien de nouveau a
#: dire, et le controle coute une lecture de ses ordres et de ses achats.
JOURS_CRON = 30


class FmaLotFabrication(models.Model):
    _inherit = "fma.lot.fabrication"

    controle_quantites = fields.Text(
        string="Contrôle des quantités",
        compute="_compute_controle_quantites",
        help="Les écarts entre les barres de LOGIKAL, le besoin matière, "
        "l'OF de débit et les achats. Vide quand la chaîne est cohérente.",
    )
    controle_quantites_empreinte = fields.Char(
        string="Empreinte du contrôle",
        copy=False,
        readonly=True,
        help="Technique : l'empreinte du dernier contrôle posté dans le fil. "
        "Le cron ne reposte que si le résultat a changé.",
    )

    @api.depends(
        "material_line_ids.product_qty",
        "production_ids.state",
        "production_ids.move_raw_ids.product_uom_qty",
    )
    def _compute_controle_quantites(self):
        """NON STOCKE, et c'est voulu.

        Le controle lit des achats et des mouvements qu'aucune relation ne
        rattache au lot : Odoo ne saurait pas quand invalider un champ
        stocke. On relit donc a l'affichage. Les @api.depends ci-dessus ne
        couvrent que le proche ; ils suffisent a rafraichir l'ecran apres une
        generation.
        """
        for lot in self:
            # MESSAGES COUPES (21/12/2026) : plus de bandeau, donc plus de
            # calcul. Le controle lit des dizaines de mouvements a chaque
            # affichage ; le faire pour ne rien montrer serait du travail
            # perdu.
            if not lot._fma_messages_actifs():
                lot.controle_quantites = False
                continue
            try:
                ecarts = lot._controle_quantites()
            except Exception:  # noqa: BLE001 — un controle ne casse pas un ecran
                _logger.exception(
                    "Controle des quantites du lot %s", lot.display_name)
                ecarts = []
            lot.controle_quantites = "\n".join(ecarts) or False

    # ------------------------------------------------------------------
    # Les cinq controles
    # ------------------------------------------------------------------
    def _controle_quantites(self, codes=None):
        """La liste des ecarts, en texte. Vide quand tout concorde.

        Toute modification de cette regle passe d'abord par
        docs/pilotage/regle-barres-lot.md et par les tests des cas reels.
        Ce que ces cinq controles mesurent y est ecrit, avec les lots ou
        chaque ecart s'est vu.
        """
        return [texte
                for _code, texte in self._controle_quantites_detaille(codes)]

    def _controle_quantites_detaille(self, codes=None):
        """``[(code, texte)]`` — le code sert a filtrer (cf. CODES_ACHAT)."""
        self.ensure_one()
        codes = codes or CODES_CONTROLE
        ecarts = []
        if "barres" in codes:
            ecarts += self._controle_barres_expliquees()
        if "metres" in codes:
            ecarts += self._controle_barres_couvrent_les_metres()
        if "of_debit" in codes:
            ecarts += self._controle_of_debit_contre_besoin()
        if "achats" in codes:
            ecarts += self._controle_achats_contre_of_debit()
        if "ordres" in codes:
            ecarts += self._controle_nombre_d_ordres()
        return ecarts

    def _controle_barres_expliquees(self):
        """1. Toute barre doit s'expliquer : LOGIKAL, ou un ecart de nomenclature.

        Une quantite differente des barres de LOGIKAL sans ecart de
        nomenclature ne vient de nulle part : quelqu'un l'a saisie a la main.
        Ce n'est pas interdit — c'est ainsi qu'on repare un manque —, mais
        cela doit se voir.

        Les champs lus appartiennent a fma_pricer_import : sans lui, il n'y a
        pas de plan de coupe LOGIKAL, et ce controle n'a rien a mesurer.
        """
        self.ensure_one()
        Ligne = self.env["fma.lot.material.line"]
        if "pricer_qty" not in Ligne._fields:
            return []
        ecarts = []
        for ligne in self.material_line_ids:
            base = ligne.pricer_qty
            if not base:
                continue
            if abs(ligne.product_qty - base) < TOLERANCE_M:
                continue
            bouge = abs(
                (ligne.debit_length or 0.0)
                - (ligne.pricer_debit_length or 0.0)) >= TOLERANCE_COUVERTURE_M
            if bouge:
                continue
            ecarts.append(("barres", _(
                "%(article)s : %(qty)s barre(s) au besoin matière, %(base)s "
                "au plan de coupe LOGIKAL, et la nomenclature de débit n'a "
                "pas bougé. Quantité saisie à la main ?",
                article=ligne.product_id.display_name,
                qty=ligne.product_qty, base=base)))
        return ecarts

    def _controle_barres_couvrent_les_metres(self):
        """2. Les barres doivent couvrir les metres a couper.

        Sinon la scie s'arrete, et c'est le seul controle dont l'issue est
        certaine : aucune chute ne rattrape une barre qui manque.
        """
        self.ensure_one()
        Ligne = self.env["fma.lot.material.line"]
        if "bar_length" not in Ligne._fields:
            return []
        ecarts = []
        for ligne in self.material_line_ids:
            longueur = ligne.bar_length or 0.0
            besoin = ligne.debit_length or 0.0
            if longueur <= 0 or besoin <= 0:
                continue
            achete = ligne.product_qty * longueur
            if achete + TOLERANCE_COUVERTURE_M >= besoin:
                continue
            ecarts.append(("metres", _(
                "%(article)s : %(qty)s barre(s) de %(longueur).2f m ne "
                "couvrent pas les %(besoin).2f m à couper — il manque "
                "%(manque).2f m.",
                article=ligne.product_id.display_name,
                qty=ligne.product_qty, longueur=longueur,
                besoin=besoin, manque=besoin - achete)))
        return ecarts

    def _controle_of_debit_contre_besoin(self):
        """3. L'OF de debit doit consommer le besoin matiere, article par article.

        Il est cree avec ``bom_id = False`` : ses composants sont recopies du
        besoin matiere. Rien ne les resynchronise ensuite, et une barre
        ajoutee au besoin apres la generation n'entre jamais dans l'ordre.

        A NE PAS CONFONDRE avec _verifier_debit_profiles, qui dit a la
        generation si un ARTICLE manque a l'ordre ou s'y trouve en trop.
        Celui-ci compare les QUANTITES, article par article : c'est l'ecart
        qui s'est vu en decembre 2026, sur des articles tous presents.
        """
        self.ensure_one()
        debit = self.production_ids.filtered(
            lambda p: p.lot_production_type == "debit"
            and p.state not in ("cancel",))[:1]
        if not debit:
            return []
        attendu = {}
        for ligne in self.material_line_ids:
            attendu[ligne.product_id] = attendu.get(
                ligne.product_id, 0.0) + self._quantite_article(
                    ligne.product_qty, ligne.product_uom_id, ligne.product_id)
        consomme = {}
        for move in debit.move_raw_ids.filtered(
                lambda m: m.state != "cancel"):
            consomme[move.product_id] = consomme.get(
                move.product_id, 0.0) + self._quantite_article(
                    move.product_uom_qty, move[uom_fname(move)], move.product_id)

        ecarts = []
        for article in sorted(set(attendu) | set(consomme),
                              key=lambda a: a.display_name or ""):
            du = attendu.get(article, 0.0)
            pris = consomme.get(article, 0.0)
            if abs(du - pris) < TOLERANCE_COUVERTURE_M:
                continue
            ecarts.append(("of_debit", _(
                "%(article)s : l'OF de débit %(of)s en consomme %(pris).2f, "
                "le besoin matière en demande %(du).2f.",
                article=article.display_name, of=debit.display_name,
                pris=pris, du=du)))
        return ecarts

    def _controle_achats_contre_of_debit(self):
        """4. Les achats doivent couvrir ce que l'OF de debit consomme.

        Un profile SANS la route « Reapprovisionner sur commande » est pris
        sur stock : aucun achat ne part, et ce n'est un defaut que si le
        stock ne suffit pas. On nomme donc le disponible a cote — meme
        lecture que _verifier_appro_debit, qui le dit une fois a la
        generation la ou ce controle le redit tant que l'ecart dure.
        """
        self.ensure_one()
        debit = self.production_ids.filtered(
            lambda p: p.lot_production_type == "debit"
            and p.state not in ("cancel",))[:1]
        if not debit:
            return []
        Ligne = self.env["purchase.order.line"]
        if "lot_fabrication_id" not in Ligne._fields:
            return []
        mto = self.env.ref(
            "stock.route_warehouse0_mto", raise_if_not_found=False)
        # TANT QUE L'OF EST AU BROUILLON, procure_method n'est pas arrete :
        # le lire alors accuserait de « pris sur stock » tous les composants
        # d'un ordre qui n'a pas encore ete confirme.
        arrete = debit.state != "draft"

        ecarts = []
        for move in debit.move_raw_ids.filtered(
                lambda m: m.state != "cancel"):
            article = move.product_id
            besoin = self._quantite_article(
                move.product_uom_qty, move[uom_fname(move)], article)
            if besoin <= 0:
                continue
            if mto and mto not in article.route_ids:
                ecarts.append(("achats", _(
                    "%(article)s : pas de route « Réapprovisionner sur "
                    "commande ». Les %(besoin).2f barre(s) seront prises sur "
                    "le stock (disponible : %(stock).2f), aucun achat ne "
                    "partira.",
                    article=article.display_name, besoin=besoin,
                    stock=self._stock_libre(article))))
                continue
            # LA ROUTE EST LA, MAIS L'ORDRE PREND SUR STOCK : c'est
            # l'emplacement source qui n'a pas de regle MTO. Meme
            # consequence — aucun achat ne partira — mais une autre cause,
            # et un autre endroit a corriger. Mesure a l'identique de
            # _verifier_appro_debit, qui le dit une fois a la generation.
            if (arrete
                    and move.procure_method != "make_to_order"
                    and move.state not in ("done", "cancel")):
                ecarts.append(("achats", _(
                    "%(article)s : en MTO mais approvisionné sur stock — "
                    "l'emplacement source de l'OF de débit n'a pas de règle "
                    "MTO. Les %(besoin).2f barre(s) seront prises sur le "
                    "stock (disponible : %(stock).2f).",
                    article=article.display_name, besoin=besoin,
                    stock=self._stock_libre(article))))
                continue
            lignes = Ligne.search([
                ("lot_fabrication_id", "=", self.id),
                ("product_id", "=", article.id),
                ("state", "!=", "cancel"),
            ])
            achete = sum(
                self._quantite_article(
                    ligne.product_qty,
                    ligne[uom_fname(Ligne)],
                    article)
                for ligne in lignes)
            if achete + TOLERANCE_COUVERTURE_M >= besoin:
                continue
            ecarts.append(("achats", _(
                "%(article)s : %(achete).2f barre(s) commandée(s) pour "
                "%(besoin).2f à l'OF de débit %(of)s — il en manque "
                "%(manque).2f.",
                article=article.display_name, achete=achete, besoin=besoin,
                of=debit.display_name, manque=besoin - achete)))
        return ecarts

    def _controle_nombre_d_ordres(self):
        """5. Un OF de debit, et un OF d'assemblage par menuiserie.

        LA PISTE DES OF EN TROP. Sur A26-11-10584, des ordres d'assemblage
        vivaient sur les lignes de la commande sans etre rattaches au lot :
        ils ne figuraient dans aucun ecran du lot, chargeaient les postes et
        reclamaient de la matiere. Un ordre qui porte une ligne de cette
        commande et aucun lot est donc signale, quel qu'en soit l'auteur.

        LA SCISSION PAR SERIE est prise en compte : une ligne de deux
        menuiseries suivies au numero de serie donne DEUX ordres. Un
        habillage, non suivi, garde un ordre entier.
        """
        self.ensure_one()
        Production = self.env["mrp.production"]
        vivants = self.production_ids.filtered(
            lambda p: p.state != "cancel")
        if not vivants:
            # RIEN DE GENERE, RIEN A DIRE. Reprocher a un lot au brouillon de
            # n'avoir aucun ordre reviendrait a lui reprocher de n'etre pas
            # encore lance : le bandeau serait allume sur tous les lots a
            # venir, et plus personne ne le regarderait.
            return []
        debits = vivants.filtered(lambda p: p.lot_production_type == "debit")
        assemblages = vivants.filtered(
            lambda p: p.lot_production_type == "assemblage")
        quincailleries = vivants.filtered(
            lambda p: p.lot_production_type == "quincaillerie")
        ecarts = []

        # AUCUN OF DE QUINCAILLERIE (22/12/2026). Il en est ne pendant la
        # journee du 21 ; celui qui survit est un reste, et il consomme une
        # quincaillerie que l'OF d'assemblage reclame aussi. « Restructurer
        # par lot » le defait. Ce controle est muet tant que les messages
        # sont coupes ; il doit rester JUSTE pour le jour ou on les rallume.
        if quincailleries:
            ecarts.append(("ordres", _(
                "%(nb)s OF de quincaillerie vivant(s) pour ce lot "
                "(%(liste)s) : il ne doit plus y en avoir aucun. La "
                "quincaillerie est consommée par les OF d'assemblage et "
                "préparée en un seul transfert « %(lot)s QUI ». Lancez "
                "« Restructurer par lot » pour le défaire.",
                nb=len(quincailleries),
                lot=self.name,
                liste=", ".join(sorted(quincailleries.mapped("name"))))))

        if len(debits) > 1:
            ecarts.append(("ordres", _(
                "%(nb)s OF de débit vivants pour ce lot (%(liste)s) : il n'en "
                "faut qu'un, les autres consommeraient la matière deux fois.",
                nb=len(debits),
                liste=", ".join(sorted(debits.mapped("name"))))))
        elif not debits and assemblages:
            ecarts.append(("ordres", _(
                "Aucun OF de débit, alors que %(nb)s OF d'assemblage "
                "existent : les barres ne seront jamais coupées.",
                nb=len(assemblages))))

        attendu = self._assemblages_attendus()
        if attendu and len(assemblages) != attendu:
            if self._chantier():
                # EN CHANTIER, « par menuiserie » ne veut rien dire :
                # l'affaire se fabrique d'un bloc. Le message doit nommer la
                # cause probable, sinon il envoie compter des menuiseries
                # qu'aucun ordre ne porte.
                ecarts.append(("ordres", _(
                    "%(nb)s OF d'assemblage, alors que l'affaire se fabrique "
                    "d'un bloc : un seul ordre est attendu (%(liste)s). Les "
                    "autres sont probablement des ordres par menuiserie "
                    "d'avant la bascule, que l'annulation a épargnés parce "
                    "qu'ils avaient démarré.",
                    nb=len(assemblages),
                    liste=", ".join(sorted(assemblages.mapped("name"))))))
            else:
                ecarts.append(("ordres", _(
                    "%(nb)s OF d'assemblage pour %(attendu)s menuiserie(s) "
                    "du lot.", nb=len(assemblages), attendu=attendu)))

        # CHANTIER, MODELE DU 10/12 : CHAQUE OF PORTE SA NOMENCLATURE.
        # C'est elle qui fait suivre l'OF quand on corrige un KIT. Un OF
        # sans nomenclature est un ordre de l'ancien modele resté en place :
        # il ne suivra plus rien, et personne ne s'en apercevra.
        #
        # Les lots encore sur l'ancien modele sont epargnes : leurs ordres
        # n'ont jamais eu de nomenclature, et les allumer tous ne dirait
        # rien d'utile.
        if (self._chantier()
                and hasattr(self, "_chantier_sur_l_ancien_modele")
                and not self._chantier_sur_l_ancien_modele()):
            sans_bom = (debits | assemblages).filtered(lambda p: not p.bom_id)
            if sans_bom:
                ecarts.append(("ordres", _(
                    "OF sans nomenclature : %(liste)s. En Chantier, l'OF de "
                    "débit suit le KIT Débit et l'OF d'assemblage suit le "
                    "produit de l'affaire ; sans nomenclature, corriger un "
                    "KIT ne les touche plus.",
                    liste=", ".join(sorted(sans_bom.mapped("name"))))))

        # Les ordres qui vivent sur les lignes de la commande sans lot.
        #
        # UNE LIGNE DE COMMANDE PEUT SE PARTAGER ENTRE DEUX LOTS — 3
        # menuiseries ici, 2 la. L'appro natif cree alors UN ordre pour les
        # 5 a la confirmation, et c'est « Generer les OF » du lot qui le
        # scinde et se l'attribue (_dispatch_productions_to_lots). Tant
        # qu'une affectation attend encore son ordre, celui qui n'a pas de
        # lot est NORMAL : il est a repartir, pas orphelin. Le signaler
        # aurait allume le lot A pour les ordres a venir du lot B.
        lignes_vente = self.line_ids.sale_line_id
        a_repartir = lignes_vente.filtered(
            lambda l: l.lot_line_ids.filtered(
                lambda a: a.product_qty > 0
                and (not a.production_id
                     or a.production_id.state == "cancel"))
        ) if "lot_line_ids" in lignes_vente._fields else lignes_vente.browse()
        lignes_vente = lignes_vente - a_repartir
        if lignes_vente and "sale_line_id" in Production._fields:
            orphelins = Production.search([
                ("sale_line_id", "in", lignes_vente.ids),
                ("lot_fabrication_id", "=", False),
                ("state", "!=", "cancel"),
            ])
            if orphelins:
                ecarts.append(("ordres", _(
                    "%(nb)s OF rattaché(s) aux lignes de la commande mais à "
                    "aucun lot : %(liste)s. Ils chargent les postes et "
                    "réclament de la matière sans apparaître dans le lot.",
                    nb=len(orphelins),
                    liste=", ".join(sorted(orphelins.mapped("name"))))))
        return ecarts

    def _assemblages_attendus(self):
        """Combien d'OF d'assemblage ce lot doit compter.

        UN SEUL EN CHANTIER : l'affaire est l'article fabrique. Depuis le
        modele du 10/12/2026, les menuiseries n'en sortent meme plus en
        co-produits — elles ne sont ni fabriquees ni achetees, seulement
        vendues et expediees. Les ordres par menuiserie des affaires
        importees avant la bascule sont des doublons, et ceux qui ont
        demarre survivent a l'annulation : les compter est ce qu'on veut.

        PAR MENUISERIE EN DIFFUS, et par exemplaire des que l'article est
        suivi au numero de serie : une ligne de deux donne deux ordres. Un
        habillage, non suivi, garde un ordre entier.
        """
        self.ensure_one()
        if self._chantier():
            return 1
        attendu = 0
        for ligne in self.line_ids:
            quantite = int(round(ligne.product_qty or 0.0))
            if quantite <= 0:
                continue
            suivi = ligne.product_id.tracking == "serial"
            menuiserie = (
                ligne.est_menuiserie
                if "est_menuiserie" in ligne._fields else True)
            attendu += quantite if (suivi and menuiserie) else 1
        return attendu

    # ------------------------------------------------------------------
    # Outils
    # ------------------------------------------------------------------
    def _chantier(self):
        """Ce lot appartient-il a la ligne Chantier ?

        Le champ vient de la ligne Chantier et n'existe pas sur toutes les
        lignees du depot : on le lit par _fields, jamais en dur.
        """
        self.ensure_one()
        return bool(self._fields.get("fma_ligne_production")) and (
            self.fma_ligne_production == "chantier")

    @api.model
    def _quantite_article(self, quantite, unite, article):
        """Ramene une quantite a l'unite de l'article.

        Les barres se comptent en BARRE, les metres en metre, et un besoin
        matiere compare a un composant d'ordre ne doit pas comparer deux
        unites differentes. Quand l'une manque, on rend la quantite telle
        quelle : mieux vaut un controle muet qu'un controle faux.
        """
        if not article or not unite or unite == article.uom_id:
            return quantite or 0.0
        try:
            return unite._compute_quantity(
                quantite or 0.0, article.uom_id, round=False)
        except Exception:  # noqa: BLE001 — unites non convertibles
            return quantite or 0.0

    @api.model
    def _stock_libre(self, article):
        for champ in ("free_qty", "qty_available"):
            if champ in article._fields:
                return article[champ] or 0.0
        return 0.0

    # ------------------------------------------------------------------
    # Ou le controle parle
    # ------------------------------------------------------------------
    def _empreinte_controle(self, ecarts):
        return hashlib.sha1(
            "\n".join(ecarts).encode("utf-8")).hexdigest() if ecarts else ""

    def _poster_controle_quantites(self, ecarts=None, activite=True):
        """Poste les ecarts dans le fil et pose une activite. Ne bloque rien.

        Rend la liste des ecarts postes, vide si le lot est sain.
        """
        self.ensure_one()
        # MESSAGES COUPES (21/12/2026) : ni note, NI ACTIVITE. Une activite
        # revient chaque matin dans la liste de taches de quelqu'un : c'est
        # le message le plus insistant des trois.
        if not self._fma_messages_actifs():
            return []
        if ecarts is None:
            ecarts = self._controle_quantites()
        empreinte = self._empreinte_controle(ecarts)
        if not ecarts:
            self.controle_quantites_empreinte = empreinte
            return []
        self._fma_note(
            body=_(
                "<b>Contrôle des quantités : %(nb)s écart(s)</b><br/>%(liste)s",
                nb=len(ecarts),
                liste="<br/>".join("- %s" % e for e in ecarts)),
            subtype_xmlid="mail.mt_note")
        if activite:
            try:
                self.activity_schedule(
                    "mail.mail_activity_data_todo",
                    summary=_("Contrôle des quantités : %s écart(s)",
                              len(ecarts)),
                    note="<br/>".join("- %s" % e for e in ecarts),
                    user_id=self._responsable_controle().id)
            except Exception:  # noqa: BLE001 — la note est deja posee
                _logger.exception(
                    "Activite de controle sur le lot %s", self.display_name)
        self.controle_quantites_empreinte = empreinte
        return ecarts

    def _responsable_controle(self):
        """A qui adresser l'activite.

        Le lot ne porte pas de responsable : son createur est ce qui s'en
        approche le plus — c'est lui qui a importe le fichier. A defaut,
        l'administrateur, pour que la tache ne tombe nulle part.
        """
        self.ensure_one()
        createur = self.create_uid
        if createur and createur.active:
            return createur
        admin = self.env.ref("base.user_admin", raise_if_not_found=False)
        return admin or self.env.user

    def action_generate_orders(self):
        """Genere, puis controle. LE CONTROLE NE BLOQUE PAS.

        Il parle apres coup, une fois les ordres et les achats en place :
        c'est le seul moment ou les quatre maillons de la chaine existent et
        peuvent etre compares.
        """
        resultat = super().action_generate_orders()
        for lot in self:
            if lot.state in ("cancel",):
                continue
            try:
                with self.env.cr.savepoint():
                    lot._poster_controle_quantites()
            except Exception:  # noqa: BLE001 — jamais au prix de la generation
                _logger.exception(
                    "Controle des quantites apres generation du lot %s",
                    lot.display_name)
        return resultat

    @api.model
    def _cron_controle_quantites(self):
        """Controle quotidien des lots vivants, et SEULEMENT ce qui a change.

        Reposter chaque matin le meme ecart ferait de ces notes un bruit de
        fond, et on cesserait de les lire. L'empreinte du dernier controle
        poste est gardee sur le lot : tant qu'elle ne bouge pas, le lot se
        tait. Un lot repare se tait aussi — son empreinte redevient vide.
        """
        # MESSAGES COUPES (21/12/2026). Le cron est aussi desactive par la
        # migration ; cette garde tient s'il est rallume par megarde.
        if not self._fma_messages_actifs():
            return True
        lots = self.search([
            ("state", "not in", ("done", "cancel")),
            ("write_date", ">=", fields.Datetime.subtract(
                fields.Datetime.now(), days=JOURS_CRON)),
        ])
        parles, vus = 0, 0
        for lot in lots:
            try:
                with self.env.cr.savepoint():
                    ecarts = lot._controle_quantites()
                    vus += 1
                    if (lot._empreinte_controle(ecarts)
                            == (lot.controle_quantites_empreinte or "")):
                        continue
                    lot._poster_controle_quantites(ecarts)
                    if ecarts:
                        parles += 1
            except Exception:  # noqa: BLE001 — un lot n'arrete pas le cron
                _logger.exception(
                    "Controle quotidien du lot %s", lot.display_name)
        _logger.info(
            "Controle des quantites : %s lot(s) relus, %s nouvelle(s) "
            "alerte(s).", vus, parles)
        return True
