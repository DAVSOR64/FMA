# -*- coding: utf-8 -*-
"""Le moteur : du cycle aux dates d'un lot, puis d'un lot au suivant.

Ce fichier ne calcule que des DATES. Il n'ecrit rien sur les ordres : la pose
des dates et la neutralisation du planificateur natif viennent apres, et
separer les deux permet de verifier les chiffres avant qu'ils ne touchent la
production.

La regle, telle que la production l'a posee :

* le cycle d'un lot se lit dans la matrice, a l'intersection de sa complexite
  la plus haute et de son nombre de menuiseries ;
* le cycle donne, pour chaque poste, le jour ou son operation COMMENCE — en
  jours OUVRES avant la fin de fabrication — et le nombre de jours ouvres
  qu'elle occupe : le montage d'un cycle 1 commence a J-3 et finit a J-2 ;
* le premier lot d'une affaire se cale sur la livraison client, moins un delai
  de securite, en jours ouvres lui aussi ;
* les lots suivants ne se calent pas sur la livraison mais **les uns sur les
  autres** : le lot 2 debite un nombre parametre de jours ouvres AVANT le lot
  1, le lot 3 avant le lot 2. Leur fin de fabrication se deduit ensuite de
  leur debit, et non l'inverse ;
* un debit qui tomberait dans le passe arrete tout. Le metier calibre le lot 1
  pour que cela n'arrive pas ; si cela arrive quand meme, c'est que l'affaire
  est deja en retard, et le planning ne doit pas faire semblant.
"""
import logging
from datetime import datetime, time, timedelta

import pytz

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

#: Jours OUVRES entre la fin du dernier OF d'assemblage — la fin de
#: fabrication du lot 1 — et la date de livraison, EN PLUS du delai de
#: securite d'Odoo.
#:
#: Code en dur a la demande de la production. Le delai de securite d'Odoo
#: (``res.company.security_lead``) sert aussi, en standard, a dater le bon de
#: livraison : il reste donc a 0 pour que l'expedition tombe le jour de
#: l'engagement. La marge de l'atelier, elle, est cette constante — cinq
#: jours ouvres, comme avant le moteur des cycles.
#:
#: Les deux s'additionnent : remonter le delai de securite avancerait
#: l'expedition ET garderait ces cinq jours devant elle.
FIN_ASSEMBLAGE_AVANT_LIVRAISON = 5


class FmaLotFabrication(models.Model):
    _inherit = "fma.lot.fabrication"

    fma_cycle_niveau_id = fields.Many2one(
        "fma.complexite.niveau",
        string="Complexité du lot",
        compute="_compute_fma_cycle",
        help="La complexité la plus haute portée par les lignes du lot, lue "
             "sur leur article depuis le chiffrage LOGIKAL. Les positions "
             "matière comptent : elles se débitent et s'assemblent avec le "
             "lot, même sans dimensions.",
    )
    fma_cycle_nb_menuiseries = fields.Integer(
        string="Menuiseries du lot",
        compute="_compute_fma_cycle",
        help="Somme des quantités des repères du lot, et non son nombre de "
             "repères : deux repères de 8 font 16 exemplaires. Les positions "
             "matière y figurent, au contraire des numéros de série et des "
             "étiquettes, qui restent réservés aux menuiseries.",
    )
    fma_cycle_id = fields.Many2one(
        "fma.cycle",
        string="Cycle",
        compute="_compute_fma_cycle",
    )
    fma_delai_appro_semaines = fields.Integer(
        string="Délai appro — DELAPP (semaines)",
        help="Délai d'approvisionnement de la matière de ce lot, en SEMAINES, "
             "repris du tableau des délais fournisseurs. Il ne décale aucune "
             "fabrication : il sert à calculer la date limite de passage de "
             "commande de l'affaire.",
    )
    fma_cycle_apercu = fields.Text(
        string="Planning du cycle",
        compute="_compute_fma_cycle_apercu",
        help="Les dates que le cycle donne, sans rien écrire. Elles se "
             "recalculent dès que la matrice ou le chiffrage changent.",
    )
    # LA COMPLEXITE DU LOT, SAISIE DANS ODOO (21/12, puis 23/12/2026).
    # Corriger l'article ne tient pas : le prochain reimport LOGIKAL y remet
    # la valeur du chiffrage. La saisie vit donc sur le LOT. Le 21/12 elle ne
    # comblait que les lignes vides ; le 23/12, david veut aussi pouvoir
    # CORRIGER une complexite LOGIKAL : renseignee, elle remplace celle du
    # chiffrage pour le choix du cycle. Elle ne sert qu'a cela — les ordres
    # gardent la complexite de LOGIKAL.
    fma_complexite_saisie_id = fields.Many2one(
        "fma.complexite.niveau",
        string="Complexité saisie",
        tracking=True,
        ondelete="restrict",
        help="Complexité du lot saisie dans Odoo, quand LOGIKAL ne l'a pas "
             "donnée ou pour la corriger. Renseignée, elle REMPLACE celle de "
             "LOGIKAL pour choisir le cycle ; vide, c'est LOGIKAL qui compte. "
             "Les OF ne sont pas modifiés. Cliquer ensuite sur « Replanifier "
             "avec ce cycle » pour redater.",
    )
    fma_complexite_logikal_id = fields.Many2one(
        "fma.complexite.niveau",
        string="Complexité LOGIKAL",
        compute="_compute_fma_cycle",
        help="La complexité la plus haute que LOGIKAL donne aux lignes du "
             "lot, sans tenir compte de la saisie. Pour voir ce qu'on corrige.",
    )
    fma_nb_lignes_sans_complexite = fields.Integer(
        string="Lignes sans complexité LOGIKAL",
        compute="_compute_fma_nb_lignes_sans_complexite",
    )

    # ------------------------------------------------------------------
    # Les deux entrees de la matrice
    # ------------------------------------------------------------------
    def _cycle_lignes(self):
        """Les lignes du lot qui entrent dans la matrice.

        TOUTES CELLES QUI PORTENT UN ARTICLE, et non les seules menuiseries.

        « est_menuiserie » exige que l'article porte une largeur ET une
        hauteur. Une POSITION MATIERE — un habillage que LOGIKAL ne dimensionne
        pas — n'en a aucune : elle ne comptait donc pas, et un lot qui n'en
        contenait qu'une se retrouvait a zero menuiserie. Sans entree dans la
        matrice, aucun cycle, et la planification retombait sur le chainage
        historique en annoncant une complexite manquante — alors que l'article
        la portait, et que les ordres l'affichaient.

        Le lot n'a pas a trancher ici ce qu'est une menuiserie : ses lignes
        sont deja celles qu'on a mises en lot, elles se debitent et
        s'assemblent avec lui, donc elles pesent sur son cycle. Le drapeau
        est_menuiserie garde son role ailleurs, celui qu'il a toujours eu :
        numero de serie, casier et etiquette — une position matiere n'en
        recoit toujours aucun.
        """
        self.ensure_one()
        return self.line_ids.filtered(lambda ligne: ligne.product_id)

    def _cycle_nb_menuiseries(self):
        """Le nombre d'exemplaires du lot, pas son nombre de reperes."""
        self.ensure_one()
        total = sum(self._cycle_lignes().mapped("product_qty"))
        return int(round(total))

    def _cycle_ligne_sans_complexite(self, ligne):
        """Cette ligne porte-t-elle une complexite LOGIKAL ?

        Meme garde que ``_cycle_niveau`` : le champ vient de
        ``sqlite_connector``, et une base de test peut ne pas l'avoir.
        """
        produit = ligne.product_id
        if "fma_complexite" not in produit._fields:
            return True
        return not (produit.fma_complexite or "").strip()

    @api.depends("line_ids.product_id")
    def _compute_fma_nb_lignes_sans_complexite(self):
        for lot in self:
            lot.fma_nb_lignes_sans_complexite = sum(
                1 for ligne in lot._cycle_lignes()
                if lot._cycle_ligne_sans_complexite(ligne)
            )

    def _cycle_niveau_logikal(self):
        """La complexite la plus haute que LOGIKAL donne au lot, ou vide.

        L'article porte la complexite telle que LOGIKAL l'ecrit : « A », ou
        « A*3 » quand le chiffreur y joint un nombre de reperes. Seule la
        lettre designe le niveau — le nombre ne dit pas qu'une menuiserie est
        plus compliquee, il dit qu'il y en a plusieurs.

        « Plus haute » se lit dans la sequence du referentiel, et non dans
        l'ordre alphabetique : le jour ou un niveau s'intercale, l'ecran de
        configuration suffit a le placer.
        """
        self.ensure_one()
        Niveau = self.env["fma.complexite.niveau"]
        par_code = {
            (niveau.code or "").strip().upper(): niveau
            for niveau in Niveau.search([])
            if niveau.code
        }
        retenu = Niveau
        for ligne in self._cycle_lignes():
            produit = ligne.product_id
            texte = produit.fma_complexite if "fma_complexite" in produit._fields else ""
            for brut in (texte or "").splitlines():
                code = brut.partition("*")[0].strip().upper()
                niveau = par_code.get(code)
                if niveau and (not retenu or niveau.sequence > retenu.sequence):
                    retenu = niveau
        return retenu

    def _cycle_niveau(self):
        """La complexite qui choisit le cycle du lot, ou un recordset vide.

        LA SAISIE DU LOT D'ABORD, LOGIKAL A DEFAUT (23/12/2026). Une
        « Complexite saisie » sur le lot REMPLACE celle du chiffrage, qu'elle
        soit plus haute ou plus basse : c'est la correction de l'atelier, elle
        fait foi. Vide, on lit LOGIKAL comme avant (la plus haute des lignes).

        Le 21/12 la saisie ne comblait que les lignes sans complexite et ne
        pouvait jamais faire baisser le niveau : david a demande le 23/12 de
        pouvoir aussi la MODIFIER, ce que cette regle-la interdisait.

        Elle ne touche jamais les ordres de fabrication — ni leur complexite,
        ni leur score, ni leur etiquette : elle ne sert qu'a choisir le cycle.
        """
        self.ensure_one()
        if self.fma_complexite_saisie_id:
            return self.fma_complexite_saisie_id
        return self._cycle_niveau_logikal()

    @api.depends("line_ids.product_qty", "line_ids.product_id",
                 "fma_complexite_saisie_id")
    def _compute_fma_cycle(self):
        Regle = self.env["fma.cycle.regle"]
        for lot in self:
            lot.fma_cycle_nb_menuiseries = lot._cycle_nb_menuiseries()
            lot.fma_complexite_logikal_id = lot._cycle_niveau_logikal()
            lot.fma_cycle_niveau_id = lot._cycle_niveau()
            lot.fma_cycle_id = False
            if not lot.fma_cycle_niveau_id or not lot.fma_cycle_nb_menuiseries:
                continue
            regle = Regle.search([
                ("niveau_id", "=", lot.fma_cycle_niveau_id.id),
                ("qte_min", "<=", lot.fma_cycle_nb_menuiseries),
                ("qte_max", ">=", lot.fma_cycle_nb_menuiseries),
            ], limit=1)
            lot.fma_cycle_id = regle.cycle_id

    def _cycle_ou_erreur(self):
        """Le cycle du lot, ou l'erreur qui dit quoi corriger."""
        self.ensure_one()
        # DEUX CAUSES, DEUX MESSAGES. L'unique message d'avant parlait de
        # complexité manquante même quand le lot n'avait aucune ligne à lire :
        # on cherchait la complexité sur les articles, où elle se trouvait
        # pourtant déjà.
        lignes = self._cycle_lignes()
        if not lignes:
            raise UserError(_(
                "Le lot %(lot)s ne porte aucune ligne d'article : il n'y a "
                "rien dont lire la complexité.",
                lot=self.display_name,
            ))
        niveau = self._cycle_niveau()
        if not niveau:
            raise UserError(_(
                "Le lot %(lot)s ne porte aucune complexité exploitable. "
                "Aucun des %(nb)s article(s) de ses lignes ne porte celle du "
                "chiffrage LOGIKAL (A, B, C, D ou E) : %(articles)s. "
                "Saisissez-la sur le lot (onglet Planning du cycle, champ "
                "Complexité saisie) puis cliquez sur « Replanifier avec ce "
                "cycle ».",
                lot=self.display_name,
                nb=len(lignes),
                articles=", ".join(
                    lignes.mapped("product_id.display_name")[:5]),
            ))
        return self.env["fma.cycle.regle"]._cycle_pour(
            niveau, self._cycle_nb_menuiseries()
        )

    # ------------------------------------------------------------------
    # Le calendrier
    # ------------------------------------------------------------------
    def _cycle_calendrier(self):
        self.ensure_one()
        return self.company_id.resource_calendar_id

    def _cycle_jour_est_ouvre(self, jour, calendrier):
        """Ce jour-la est-il travaille selon le calendrier de la societe ?

        On interroge le calendrier plutot que le seul jour de la semaine :
        c'est lui qui porte les feries et les fermetures d'entreprise. Meme
        idiome que mrp_capacity_planning, qui teste deja l'existence d'un
        intervalle de travail sur la journee.
        """
        fuseau = pytz.timezone(calendrier.tz or "UTC")
        ouverture = fuseau.localize(datetime.combine(jour, time.min))
        fermeture = fuseau.localize(datetime.combine(jour, time.max))
        intervalles = calendrier._work_intervals_batch(ouverture, fermeture)
        return bool(intervalles.get(False))

    def _cycle_jours_ouvres(self, depart, jours):
        """``depart`` decale de ``jours`` jours OUVRES, positif ou negatif.

        LA CONVENTION, explicite parce qu'elle decidait tout en silence :
        J-0 est le jour de depart lui-meme, J-1 le premier jour ouvre
        STRICTEMENT avant lui. Le vitrage a J-1 tombe donc la veille ouvree
        de la fin de fabrication, et non le jour meme.

        Le comptage se fait ici, jour par jour, au lieu de passer par
        ``plan_days``. Cette methode d'Odoo compte le jour de depart dans son
        total selon les versions, ce qui decalait tout le cycle d'un rang
        sans que rien ne le signale — un planning faux d'un jour reste
        credible, c'est ce qui le rend dangereux.

        Le calendrier de la societe porte les week-ends, les feries et les
        fermetures d'entreprise. Les conges d'un salarie n'y sont pas, et
        c'est voulu : une absence reduit la capacite d'un poste, elle ne
        deplace pas un lot, qui n'est affecte a personne.
        """
        self.ensure_one()
        depart = fields.Datetime.to_datetime(depart)
        jours = int(jours or 0)
        if not jours:
            return depart
        calendrier = self._cycle_calendrier()
        if not calendrier:
            # Sans calendrier exploitable, des jours calendaires valent mieux
            # qu'une absence de date, qui laisserait le lot non planifie.
            _logger.warning(
                "Lot %s : pas de calendrier societe, decalage en jours "
                "calendaires", self.display_name,
            )
            return depart + timedelta(days=jours)

        pas = 1 if jours > 0 else -1
        restants = abs(jours)
        jour = depart.date()
        # Deux ans de marge : au-dela, c'est le calendrier qui est vide, et
        # mieux vaut le dire que boucler.
        for _garde in range(730):
            if not restants:
                break
            jour += timedelta(days=pas)
            if self._cycle_jour_est_ouvre(jour, calendrier):
                restants -= 1
        if restants:
            raise UserError(_(
                "Le calendrier « %(calendrier)s » ne comporte pas assez de "
                "jours ouvrés pour décaler le lot %(lot)s de %(jours)s jours. "
                "Vérifiez ses heures de travail.",
                calendrier=calendrier.display_name,
                lot=self.display_name,
                jours=jours,
            ))
        return datetime.combine(jour, depart.time())

    def _cycle_jours_securite(self):
        """DELLOG : delai de securite d'Odoo + marge fixe de l'atelier.

        En jours OUVRES, alors qu'Odoo compte le sien en jours calendaires.

        POURQUOI DEUX TERMES. ``security_lead`` ne nous appartient pas : le
        natif s'en sert pour dater le bon de livraison par rapport a
        l'engagement client. Il est a 0 chez FMA, pour que l'expedition
        tombe le jour promis — et la fin de fabrication tombait donc le jour
        meme de la livraison, sans aucune marge pour l'atelier.
        FIN_ASSEMBLAGE_AVANT_LIVRAISON est cette marge, et elle est a part
        precisement pour qu'on puisse regler l'un sans toucher a l'autre.

        Pas de second REGLAGE pour autant : une constante, pas un champ de
        societe. Deux marges configurables finissent par diverger, et
        personne ne saurait plus laquelle explique une date.
        """
        self.ensure_one()
        societe = self.company_id
        if "security_lead" not in societe._fields:
            return FIN_ASSEMBLAGE_AVANT_LIVRAISON
        return (int(round(societe.security_lead or 0.0))
                + FIN_ASSEMBLAGE_AVANT_LIVRAISON)

    def _cycle_decalage_entre_lots(self):
        self.ensure_one()
        return self.company_id.fma_lot_decalage_entre_lots or 0

    # ------------------------------------------------------------------
    # Les dates d'un lot
    # ------------------------------------------------------------------
    def _cycle_dates_depuis_fin(self, fin_de_fab, cycle=None):
        """{id de poste: (debut, fin)} pour une fin de fabrication donnee.

        Chaque poste recule de son propre nombre de jours ouvres. Le couple
        rendu porte le premier et le DERNIER jour de l'operation : ils sont
        egaux pour une operation d'une journee, distincts pour un montage qui
        court sur deux jours. La fin de fabrication elle-meme figure dans le
        resultat sous la cle ``False``, pour que l'appelant n'ait pas a la
        recalculer.
        """
        self.ensure_one()
        cycle = cycle or self._cycle_ou_erreur()
        fin_fab = fields.Datetime.to_datetime(fin_de_fab)
        dates = {False: (fin_fab, fin_fab)}
        for poste_id, (av_debut, av_terme) in cycle._plages_par_poste().items():
            debut = (
                fin_fab if not av_debut
                else self._cycle_jours_ouvres(fin_fab, -av_debut)
            )
            terme = (
                fin_fab if not av_terme
                else self._cycle_jours_ouvres(fin_fab, -av_terme)
            )
            dates[poste_id] = (debut, terme)
        return dates

    def _cycle_premier_poste(self, cycle=None):
        """Le poste qui ouvre le cycle, et son decalage.

        C'est le debit dans tous les cycles d'aujourd'hui, mais on le designe
        par son RANG — le decalage le plus grand — et non par son nom : le
        jour ou une operation se place avant lui, le chainage des lots doit
        suivre sans qu'on y revienne.
        """
        self.ensure_one()
        cycle = cycle or self._cycle_ou_erreur()
        operations = cycle.operation_ids.sorted(
            lambda o: o.jours_avant_fin, reverse=True
        )
        if not operations:
            raise UserError(_(
                "Le cycle %(cycle)s ne porte aucune opération : il ne peut "
                "dater aucun lot.",
                cycle=cycle.display_name,
            ))
        return operations[0].workcenter_id, operations[0].jours_avant_fin

    # ------------------------------------------------------------------
    # L'affaire : les lots s'enchainent les uns derriere les autres
    # ------------------------------------------------------------------
    def _cycle_lots_de_l_affaire(self):
        """Les lots de la meme commande, dans l'ordre de leur NUMERO.

        Le numero d'un lot est son rang parmi ceux de sa commande, par ordre
        de creation : c'est celui que l'ecran affiche — « A26-00-00002 - Lot
        3 » — et celui dont l'atelier parle. Il n'est pas stocke, il se
        recalcule, et c'est ce qui le rend juste apres un reimport.
        """
        self.ensure_one()
        commande = self.line_ids.order_id[:1]
        if not commande:
            return self
        return self.sudo().search(
            [("line_ids.order_id", "=", commande.id),
             ("state", "!=", "cancel")],
            order="id",
        )

    def _cycle_date_livraison(self):
        """La date de livraison engagee de la commande du lot."""
        self.ensure_one()
        commande = self.line_ids.order_id[:1]
        if not commande:
            return False
        brut = (
            commande.commitment_date
            or getattr(commande, "so_date_de_livraison_prevu", False)
            or getattr(commande, "x_studio_date_de_livraison_prevu", False)
        )
        return fields.Datetime.to_datetime(brut)

    def _cycle_planifier_affaire(self, controler_passe=True):
        """Les dates de TOUS les lots de l'affaire, sans rien ecrire.

        Renvoie ``{id de lot: {id de poste ou False: date}}``, ``False``
        portant la fin de fabrication du lot.

        Le recalcul porte sur l'affaire entiere a chaque appel, et non sur le
        seul lot qui vient d'arriver. Un decalage applique au coup par coup
        derivrait : reimporter deux fois le lot 2 le reculerait deux fois.
        """
        self.ensure_one()
        lots = self._cycle_lots_de_l_affaire()
        livraison = self._cycle_date_livraison()
        if not livraison:
            raise UserError(_(
                "La commande du lot %(lot)s n'a pas de date de livraison "
                "prévue : aucun cycle ne peut être calé dessus.",
                lot=self.display_name,
            ))

        decalage = self._cycle_decalage_entre_lots()
        aujourd_hui = fields.Datetime.now()
        resultat = {}
        debit_lot_1 = False
        appro_lot_1 = 0

        for rang, lot in enumerate(lots, start=1):
            cycle = lot._cycle_ou_erreur()
            poste_debit, jours_debit = lot._cycle_premier_poste(cycle)

            if rang == 1:
                # FF_1 = LIV - DELLOG (delai de securite Odoo + 5 jours
                # ouvres), puis DEB_1 = FF_1 - CYC_1.
                fin = lot._cycle_jours_ouvres(
                    livraison, -lot._cycle_jours_securite()
                )
                debit = lot._cycle_jours_ouvres(fin, -jours_debit)
                debit_lot_1 = debit
                appro_lot_1 = lot.fma_delai_appro_semaines or 0
            else:
                # DEB_L = DEB_1 - X * (L-1), et non DEB_(L-1) - X.
                # Le resultat est le meme tant que X ne change pas, mais la
                # formule du CDC ne derive pas : un lot reimporte au milieu
                # de la chaine ne decale plus ceux qui le suivent.
                debit = lot._cycle_jours_ouvres(
                    debit_lot_1, -decalage * (rang - 1)
                )
                # FF_L se DEDUIT du debit du lot, et non l'inverse.
                fin = lot._cycle_jours_ouvres(debit, jours_debit)

            if controler_passe and debit.date() < aujourd_hui.date():
                raise UserError(_(
                    "Le débit du lot %(lot)s tomberait le %(date)s, dans le "
                    "passé. L'affaire est en retard sur son plan : reprendre "
                    "la date de livraison, le découpage en lots, ou le "
                    "décalage entre lots (%(decalage)s jours ouvrés) avant de "
                    "planifier.",
                    lot=lot.display_name,
                    date=fields.Date.to_string(debit.date()),
                    decalage=decalage,
                ))

            resultat[lot.id] = lot._cycle_dates_depuis_fin(fin, cycle)

        # CDE = DEB_1 - DELAPP_1 - X * (N-1).
        # UNE SEULE date pour toute l'affaire : la matiere est commandee en
        # une fois, et elle doit couvrir le lot qui debite le plus tot — donc
        # le dernier, d'ou le X * (N-1).
        #
        # LE DELAI DE PREPARATION MATIERE DU CDC N'Y FIGURE PAS. Il est
        # calcule en amont et change d'une affaire a l'autre : en faire une
        # constante de societe aurait fige ce qui varie. La date rendue ici
        # est donc la limite AVANT prise en compte de cette preparation.
        if debit_lot_1:
            jours_appro = appro_lot_1 * 5
            commande = self._cycle_jours_ouvres(
                debit_lot_1,
                -(jours_appro + decalage * (len(lots) - 1)),
            )
            resultat["commande"] = commande

        return resultat

    # ------------------------------------------------------------------
    # L'apercu, pour verifier avant d'ecrire
    # ------------------------------------------------------------------
    @api.depends("fma_cycle_id", "line_ids.order_id",
                 "fma_complexite_saisie_id")
    def _compute_fma_cycle_apercu(self):
        for lot in self:
            lot.fma_cycle_apercu = lot._cycle_texte_apercu()

    def _cycle_texte_apercu(self):
        self.ensure_one()
        try:
            dates = self._cycle_planifier_affaire(controler_passe=False)
        except UserError as erreur:
            return str(erreur)

        lignes = []
        for lot in self._cycle_lots_de_l_affaire():
            mes_dates = dates.get(lot.id)
            if not mes_dates:
                continue
            marque = " <<<" if lot.id == self.id else ""
            lignes.append("%s — cycle %s, %s menuiserie(s), complexité %s%s" % (
                lot.display_name,
                lot.fma_cycle_id.name or "?",
                lot.fma_cycle_nb_menuiseries,
                lot.fma_cycle_niveau_id.code or "?",
                marque,
            ))
            postes = self.env["mrp.workcenter"].browse(
                [cle for cle in mes_dates if cle]
            )
            for poste in postes.sorted(lambda p: mes_dates[p.id][0]):
                debut, terme = mes_dates[poste.id]
                quand = fields.Date.to_string(debut.date())
                if terme.date() != debut.date():
                    quand = "%s au %s" % (
                        quand, fields.Date.to_string(terme.date())
                    )
                lignes.append("    %-28s %s" % (poste.display_name, quand))
            lignes.append("    %-28s %s" % (
                "FIN DE FABRICATION",
                fields.Date.to_string(mes_dates[False][0].date()),
            ))
            lignes.append("")

        commande = dates.get("commande")
        if commande:
            lignes.append("DATE LIMITE DE PASSAGE DE COMMANDE (affaire) : %s"
                          % fields.Date.to_string(commande.date()))
            lignes.append("    = débit du lot 1 - délai appro"
                          " - décalage x (nb lots - 1), hors prépa matière")
        return "\n".join(lignes)

    # ------------------------------------------------------------------
    # Du cycle aux ordres : ici seulement, on ecrit
    # ------------------------------------------------------------------
    def _cycle_dates_ordre(self, ordre, mes_dates):
        """Les dates que le cycle donne aux ordres de travail de ``ordre``.

        NE REND QUE DES VALEURS, N'ECRIT RIEN : ``(plages, postes_inconnus)``,
        ou chaque plage vaut ``{"ot": ..., "debut": ..., "fin": ...}``.

        La separation n'est pas une elegance, c'est la correction d'un bug.
        Cette methode ECRIVAIT les dates des ordres de travail au fil du
        calcul, et son appelant datait l'ordre de fabrication ENSUITE — or
        ecrire date_start sur un OF fait replanifier ses OT par Odoo, donc
        VIDER les dates qu'on venait d'y poser. Le fil annoncait « 38
        operations datees » et les 38 ressortaient a False. Odoo recalculait
        alors lui-meme la fin de l'OF, six mois plus loin, et c'est cette
        date que le lot affichait en « Fin de fabrication ».

        Le retroplanning natif du module de capacite fait l'inverse depuis
        longtemps — « L'OF D'ABORD, LES OT ENSUITE », cf.
        compute_macro_schedule_from_sale. Le commentaire de _cycle_ecrire_lot
        l'affirmait deja ; le code, lui, faisait le contraire.

        Un ordre de travail dont le poste n'est pas nomme par le cycle n'est
        PAS date : le cycle ne pretend pas connaitre un poste qu'on ne lui a
        pas decrit, et une date inventee serait pire qu'une date absente.
        """
        self.ensure_one()
        plages, inconnus = [], set()
        for ot in ordre.workorder_ids:
            if ot.state in ("done", "cancel"):
                continue
            plage = mes_dates.get(ot.workcenter_id.id)
            if not plage:
                inconnus.add(ot.workcenter_id.display_name or _("sans poste"))
                continue
            debut, terme = plage
            plages.append({
                "ot": ot,
                "debut": self._cycle_matin(ordre, debut.date(), ot.workcenter_id),
                "fin": self._cycle_soir(ordre, terme.date(), ot.workcenter_id),
            })
        return plages, inconnus

    def _cycle_ecrire_ordre(self, ordre, plages):
        """Pose les dates sur l'OF puis sur ses operations, dans CET ordre.

        Ecrire l'OF efface les dates de ses OT ; les ecrire apres, rien ne
        vient plus les effacer derriere. ``start_dt`` est passe explicitement
        pour cette raison : _update_mo_dates_from_macro saurait le relire sur
        les OT, mais elles ne sont pas encore ecrites.
        """
        # AVANT TOUTE ECRITURE : remettre les operations dans l'ordre reel.
        # Odoo reporte sur l'OF la date de son PREMIER ordre de travail au
        # sens du champ natif `sequence`, reste dans l'ordre de creation de
        # la gamme. Resequencer ici fait que ce premier est bien le plus
        # tot ; sinon l'ecriture des operations, juste apres, ecrase la date
        # de debut que nous venons de poser.
        if hasattr(ordre, "_resequence_workorders_from_workcenter_code"):
            ordre._resequence_workorders_from_workcenter_code()

        debuts = [p["debut"] for p in plages]
        fins = [p["fin"] for p in plages]

        # 1. L'ordre de fabrication. « Fin de fab » AUSSI, et pas seulement
        #    date_finished : macro_forced_end est la borne que l'ordonnanceur
        #    lit et que « Replanifier » reprend.
        if hasattr(ordre, "_set_date_fin_de_fab"):
            ordre._set_date_fin_de_fab(max(fins))
        if hasattr(ordre, "_update_mo_dates_from_macro"):
            ordre._update_mo_dates_from_macro(
                forced_end_dt=max(fins), start_dt=min(debuts),
            )
        else:
            ordre.sudo().write({
                "date_start": min(debuts), "date_finished": max(fins),
            })

        # 2. Ses operations.
        for plage in plages:
            ot = plage["ot"]
            if hasattr(ordre, "_write_wo_schedule_debug"):
                ordre._write_wo_schedule_debug(
                    ot, plage["debut"], plage["debut"], plage["fin"])
            else:
                vals = {"date_start": plage["debut"],
                        "date_finished": plage["fin"]}
                if "macro_planned_start" in ot._fields:
                    vals["macro_planned_start"] = plage["debut"]
                # bypass_duration_calculation : sinon Odoo 19 remplace la fin
                # du cycle par plan_hours, et recalcule la duree depuis les
                # dates (cf. mrp_capacity_planning, _write_wo_schedule_debug).
                ot.sudo().with_context(
                    bypass_duration_calculation=True).write(vals)

        # 3. LA FIN DE L'OF, EN DERNIER — et c'est la tout le correctif.
        #
        #    En 19.0, mrp.production.date_finished est un compute STOCKE :
        #
        #        @api.depends('company_id', 'date_start', 'is_planned',
        #                     'product_id', 'workorder_ids.duration_expected')
        #        def _compute_date_finished(self):
        #            if not date_start or production.is_planned or done:
        #                continue
        #            ... date_start + produce_delay, puis la disponibilite
        #            des postes de charge ...
        #
        #    et is_planned vaut « au moins une operation porte ses deux
        #    dates ». Ecrire l'OF efface les dates de ses OT : is_planned
        #    retombe a False, la garde ne retient plus rien, et Odoo
        #    RECALCULE date_finished depuis la disponibilite des postes —
        #    d'ou les six mois d'ecart. Les OT dates ensuite, is_planned
        #    repasse a True, le calcul retombe sur « continue »... et
        #    conserve la valeur fausse qu'il venait de poser.
        #
        #    Dater l'OF avant ses OT ne suffisait donc pas : il faut
        #    reposer sa FIN une fois les operations datees, quand la garde
        #    protege de nouveau. D'ou cet ordre : debut de l'OF, operations,
        #    fin de l'OF.
        ordre.flush_recordset()
        ordre.invalidate_recordset(["date_finished", "is_planned"])
        voulue = max(fins)
        if ordre.date_finished != voulue:
            ordre.sudo().with_context(
                mail_notrack=True,
                from_macro_update=True,
                skip_macro_recalc=True,
            ).write({"date_finished": voulue})
            ordre.flush_recordset()
            ordre.invalidate_recordset(["date_finished"])

        if hasattr(ordre, "_update_components_picking_dates"):
            ordre._update_components_picking_dates()

        # Et on le DIT si elle n'a pas tenu : une date fausse qui se corrige
        # toute seule au prochain clic est un piege, une date fausse annoncee
        # est un diagnostic.
        if ordre.date_finished != voulue:
            return _(
                "%(of)s : fin de fabrication posée au %(voulue)s, "
                "ramenée au %(obtenue)s par Odoo (operations planifiées : "
                "%(plan)s).",
                of=ordre.name,
                voulue=fields.Datetime.to_string(voulue),
                obtenue=fields.Datetime.to_string(ordre.date_finished),
                plan=_("oui") if ordre.is_planned else _("non"),
            )
        return ""

    def _cycle_matin(self, ordre, jour, poste):
        """Le debut de journee du poste, ou 07h30 a defaut.

        ``mrp_capacity_planning`` n'est pas une dependance declaree de ce
        module : quand il est la, on reprend SES heures d'ouverture, pour que
        le cycle et le retroplanning natif datent a la meme heure. Sans lui,
        une heure fixe vaut mieux qu'une erreur.
        """
        if hasattr(ordre, "_morning_dt"):
            return ordre._morning_dt(jour, poste)
        return datetime.combine(jour, time(7, 30))

    def _cycle_soir(self, ordre, jour, poste):
        """La fin de journee du poste, ou 17h00 a defaut."""
        if hasattr(ordre, "_evening_dt"):
            return ordre._evening_dt(jour, poste)
        return datetime.combine(jour, time(17, 0))

    def _cycle_ecrire_lot(self, mes_dates):
        """Ecrit sur les ordres de CE lot les dates que ``mes_dates`` porte.

        Rend ``(ordres dates, operations datees, postes inconnus, fins
        refusees)``. Rien de metier ici : la regle est dans le calcul, ce bloc ne fait que poser.
        """
        self.ensure_one()
        ordres_dates, ot_dates, inconnus, refuses = 0, 0, set(), []
        for ordre in self.production_ids.filtered(
            lambda p: p.state not in ("done", "cancel")
        ):
            plages, manquants = self._cycle_dates_ordre(ordre, mes_dates)
            inconnus |= manquants
            if not plages:
                continue
            ot_dates += len(plages)
            ordres_dates += 1
            refus = self._cycle_ecrire_ordre(ordre, plages)
            if refus:
                refuses.append(refus)
        return ordres_dates, ot_dates, inconnus, refuses

    def _cycle_appliquer_dates(self, controler_passe=True):
        """Pose sur les ordres les dates que le cycle calcule.

        C'est le pendant ecrivain de ``_cycle_planifier_affaire``, qui lui ne
        fait que calculer. La separation est voulue : l'apercu permet de lire
        les chiffres avant qu'ils ne touchent la production, et ce qui est
        ecrit ici est exactement ce que l'apercu montrait.

        Le recalcul porte sur l'AFFAIRE entiere, pas sur le seul lot : les
        lots se calent les uns sur les autres, dater celui-ci seul le ferait
        deriver par rapport aux siens.

        Les ordres termines ou annules ne sont pas touches — ce qui est fait
        est fait — et leurs ordres de travail non plus.
        """
        self.ensure_one()
        dates = self._cycle_planifier_affaire(controler_passe=controler_passe)

        ordres_dates, ot_dates, inconnus, refuses = 0, 0, set(), []
        for lot in self._cycle_lots_de_l_affaire():
            mes_dates = dates.get(lot.id)
            if not mes_dates:
                continue
            ordres, ots, manquants, refus = lot._cycle_ecrire_lot(mes_dates)
            ordres_dates += ordres
            ot_dates += ots
            inconnus |= manquants
            refuses += refus
        self.env.cr.flush()

        mes_dates = dates.get(self.id) or {}
        corps = [_(
            "Planification par le cycle %(cycle)s : %(ordres)s ordre(s) et "
            "%(ot)s opération(s) datés sur l'affaire. Fin de fabrication du "
            "lot au %(fin)s.",
            cycle=self.fma_cycle_id.display_name or "?",
            ordres=ordres_dates,
            ot=ot_dates,
            fin=(fields.Date.to_string(mes_dates[False][0].date())
                 if mes_dates.get(False) else "?"),
        )]
        if inconnus:
            corps.append(_(
                "<br/><b>Postes absents du cycle, non datés</b> : %(postes)s. "
                "Leurs opérations gardent les dates qu'elles avaient. "
                "Ajoutez-les au cycle pour qu'il les pilote.",
                postes=", ".join(sorted(inconnus)),
            ))
        if refuses:
            corps.append(_(
                "<br/><b>Fins de fabrication non tenues</b> :<br/>%(liste)s",
                liste="<br/>".join(refuses),
            ))
        commande = dates.get("commande")
        if commande:
            corps.append(_(
                "<br/>Date limite de passage de commande de l'affaire : "
                "%(date)s.", date=fields.Date.to_string(commande.date()),
            ))
        self._fma_note(body="".join(corps))
        return True

    def action_fma_cycle_planifier(self):
        """Bouton : le cycle date les ordres de toute l'affaire."""
        for lot in self:
            lot._cycle_appliquer_dates()
        return True

    def _cycle_appliquer_depuis_fin(self, fin_de_fab):
        """Date les ordres de CE lot depuis une fin de fabrication imposée.

        L'ordonnanceur tient le banc de debit et impose parfois sa date : on
        garde alors la forme du cycle — les ecarts entre postes restent ceux
        de la matrice — mais on la cale sur la fin qu'il donne, et sur ce lot
        seul. Les autres lots de l'affaire ne bougent pas : s'ils devaient
        suivre, c'est toute l'affaire qu'il faut replanifier.
        """
        self.ensure_one()
        mes_dates = self._cycle_dates_depuis_fin(fin_de_fab)
        ordres, ots, inconnus, refuses = self._cycle_ecrire_lot(mes_dates)
        corps = [_(
            "Replanification par le cycle %(cycle)s depuis la fin imposée du "
            "%(fin)s : %(ordres)s ordre(s) et %(ot)s opération(s) datés.",
            cycle=self.fma_cycle_id.display_name or "?",
            fin=fields.Date.to_string(
                fields.Datetime.to_datetime(fin_de_fab).date()),
            ordres=ordres, ot=ots,
        )]
        if inconnus:
            corps.append(_(
                "<br/><b>Postes absents du cycle, non datés</b> : %(postes)s.",
                postes=", ".join(sorted(inconnus)),
            ))
        self._fma_note(body="".join(corps))
        return bool(ordres)

    def _planifier_lot(self, fin_forcee=None):
        """La planification du lot : le cycle d'abord, le chaînage en secours.

        Le cycle ne peut pas tout dater : un lot dont les menuiseries ne
        portent aucune complexité, une affaire sans date de livraison, un
        couple complexité/quantité absent de la matrice. Dans ces cas-la, le
        chainage historique reprend la main plutot que de laisser des ordres
        sans dates — et la raison est ecrite dans le fil du lot, pour qu'on
        sache quoi corriger dans la configuration.
        """
        self.ensure_one()
        try:
            if fin_forcee:
                return self._cycle_appliquer_depuis_fin(fin_forcee)
            return self._cycle_appliquer_dates()
        except UserError as erreur:
            self._fma_note(body=_(
                "Le cycle n'a pas pu dater ce lot : %(erreur)s<br/>"
                "Planification par le chaînage historique "
                "(assemblages depuis la livraison, débit la veille).",
                erreur=erreur,
            ))
        return self._chainer_debit_et_assemblage(fin_forcee=fin_forcee)
