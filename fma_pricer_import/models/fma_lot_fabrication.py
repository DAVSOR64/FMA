# -*- coding: utf-8 -*-
"""Rattachement d'un lot Odoo au lot du pricer, et suivi des manques d'import."""
import math
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError

#: Marge entre l'ecriture des nomenclatures de debit et celle de la date du
#: lot. L'import ecrit les nomenclatures pendant _sync_sale_lines, puis date
#: le lot a la fin de _sync_lot : quelques secondes plus tard, parfois
#: davantage sur une grosse affaire. Sans cette marge, l'import se
#: signalerait lui-meme comme « modification apres coup ».
MARGE_NOMENCLATURE = timedelta(minutes=2)


class FmaLotFabrication(models.Model):
    _inherit = "fma.lot.fabrication"

    # LE DETAIL DES COUPES, que la nomenclature ne sait pas porter : elle dit
    # un besoin cumule par reference et teinte, la scie veut des longueurs.
    cut_line_ids = fields.One2many(
        "fma.lot.cut.line",
        "lot_id",
        string="Coupes",
        readonly=True,
    )

    pricer_lot_key = fields.Char(
        string="Cle du lot pricer",
        index=True,
        copy=False,
        help="Identifiant du lot chez le pricer (GUID de la phase LOGIKAL). "
        "Sert a retrouver le lot lors d'un reimport : redeposer le fichier "
        "d'un lot corrige met a jour ce lot-la et ne touche pas aux autres.",
    )
    import_issues = fields.Text(
        string="Manques a l'import",
        copy=False,
        readonly=True,
        help="Ce que le fichier du pricer decrivait et qui n'a pas pu etre "
        "repris dans Odoo, faute d'article ou de ligne de devis "
        "correspondante.",
    )
    import_incomplete = fields.Boolean(
        string="Import incomplet",
        compute="_compute_import_incomplete",
        store=True,
        help="Le lot a ete cree, mais une partie de ce que decrivait le "
        "fichier manque. Il ne peut pas etre confirme tant que le manque "
        "n'est pas leve ou assume.",
    )

    date_besoin_matiere = fields.Datetime(
        string="Besoin matière établi le",
        readonly=True,
        copy=False,
        help="Date à laquelle le besoin matière (barres) a été écrit par "
        "l'import ou repris des nomenclatures de débit. Une nomenclature de "
        "débit modifiée après cette date n'est pas reprise.",
    )

    debit_bom_modifiee = fields.Boolean(
        string="Nomenclature de débit modifiée",
        compute="_compute_debit_bom_modifiee",
        help="Au moins un ensemble débité du lot a vu sa nomenclature "
        "changer après l'écriture du besoin matière.",
    )
    debit_bom_modifiee_detail = fields.Text(
        string="Nomenclatures de débit modifiées",
        compute="_compute_debit_bom_modifiee",
    )

    debit_length = fields.Float(
        string="Besoin debit (m)",
        compute="_compute_debit_lengths",
        store=True,
        digits="Product Unit of Measure",
        help="Metres lineaires de profiles necessaires aux menuiseries du lot.",
    )
    purchased_length = fields.Float(
        string="Barres achetees (m)",
        compute="_compute_debit_lengths",
        store=True,
        digits="Product Unit of Measure",
    )
    loss_rate = fields.Float(
        string="Chute (%)",
        compute="_compute_debit_lengths",
        store=True,
        digits=(5, 1),
        help="Ecart entre les barres sorties du stock a l'OF de debit et les "
        "metres qui entrent en en-cours. C'est la chute reelle du lot.",
    )

    @api.depends(
        "material_line_ids.debit_length", "material_line_ids.purchased_length"
    )
    def _compute_debit_lengths(self):
        for lot in self:
            besoin = sum(lot.material_line_ids.mapped("debit_length"))
            achete = sum(lot.material_line_ids.mapped("purchased_length"))
            lot.debit_length = besoin
            lot.purchased_length = achete
            lot.loss_rate = 100.0 * (achete - besoin) / achete if achete else 0.0

    @api.depends("import_issues")
    def _compute_import_incomplete(self):
        for lot in self:
            lot.import_incomplete = bool(lot.import_issues)

    def action_confirm(self):
        """Refuse de confirmer un lot dont l'import est incomplet.

        L'import, lui, ne bloque pas : un article introuvable n'invalide ni le
        lot ni son affectation. Mais confirmer un lot dont le besoin matiere
        est partiel reviendrait a lancer les achats avec des barres en moins —
        c'est la que le blocage a un sens.
        """
        blocked = self.filtered(
            lambda lot: lot.state == "draft" and lot.import_incomplete
        )
        if blocked:
            raise UserError(
                _(
                    "Ces lots ont ete importes de facon incomplete :\n\n"
                    "%(detail)s\n\n"
                    "Corrigez les articles manquants et redeposez le fichier "
                    "du lot, ou utilisez « Ignorer les manques » si le besoin "
                    "matiere a ete complete a la main.",
                    detail="\n\n".join(
                        "%s :\n%s" % (lot.display_name, lot.import_issues)
                        for lot in blocked
                    ),
                )
            )
        return super().action_confirm()

    def action_ignore_import_issues(self):
        """Assume les manques : le besoin matiere a ete complete a la main."""
        for lot in self:
            if not lot.import_issues:
                continue
            lot.message_post(
                body=_(
                    "Manques d'import assumes :<br/><pre>%s</pre>",
                    lot.import_issues,
                )
            )
            lot.import_issues = False
        return True

    # ------------------------------------------------------------------
    # Nomenclatures de debit modifiees apres l'import
    # ------------------------------------------------------------------
    def _of_debit_actif(self):
        """L'OF de debit du lot, s'il en existe un qui compte encore.

        Ni termine ni annule : un ordre annule ne consomme plus rien, et le
        besoin matiere redevient donc modifiable.
        """
        self.ensure_one()
        return self.production_ids.filtered(
            lambda p: p.lot_production_type == "debit"
            and p.state not in ("done", "cancel")
        )[:1]

    def _nomenclatures_debit_modifiees(self):
        """``{ensemble debite: date}`` des nomenclatures changees apres coup.

        POURQUOI CE CONTROLE EXISTE. L'OF de debit est cree avec
        ``bom_id = False`` : ses composants viennent de l'onglet Besoin
        matiere, ecrit a l'import depuis le plan de coupe du pricer. La
        nomenclature de l'ensemble debite (« <repere>-DEB ») est ecrite a
        cote, pour l'information et la valorisation — elle ne pilote NI l'OF
        de debit, NI les achats, qui naissent de ses composants.

        Modifier cette nomenclature dans Odoo apres l'import ne change donc
        rien a ce qu'on fabrique et a ce qu'on achete. C'est ce silence qui a
        coute une affaire (A26-08-03472) : la correction paraissait faite.

        « Modifiee » se mesure sur la nomenclature ET ses lignes : ajouter un
        profile ne touche pas au write_date de l'en-tete. Une nomenclature
        creee apres l'import est couverte par la meme mesure, son write_date
        valant au moins sa creation.

        Sans ``date_besoin_matiere``, on ne rend RIEN : pas de repere, pas de
        verdict. Mieux vaut ne rien dire que tout signaler.
        """
        self.ensure_one()
        if not self.date_besoin_matiere:
            return {}
        borne = self.date_besoin_matiere + MARGE_NOMENCLATURE
        Bom = self.env["mrp.bom"]
        modifiees = {}
        for article in self.line_ids.product_debit_id:
            boms = Bom.search([
                ("product_tmpl_id", "=", article.product_tmpl_id.id),
                ("type", "=", "normal"),
            ])
            if not boms:
                continue
            dates = [b.write_date for b in boms if b.write_date]
            dates += [l.write_date for l in boms.bom_line_ids if l.write_date]
            if not dates:
                continue
            derniere = max(dates)
            if derniere > borne:
                modifiees[article] = derniere
        return modifiees

    @api.depends("date_besoin_matiere", "line_ids.product_debit_id")
    def _compute_debit_bom_modifiee(self):
        """Calcul NON STOCKE, et c'est voulu.

        La donnee qu'on mesure vit sur mrp.bom et ses lignes, qu'aucune
        relation ne rattache au lot : Odoo ne saurait pas quand invalider un
        champ stocke. On relit donc a chaque affichage — quelques
        nomenclatures par lot, le cout est negligeable.
        """
        for lot in self:
            modifiees = lot._nomenclatures_debit_modifiees()
            lot.debit_bom_modifiee = bool(modifiees)
            lot.debit_bom_modifiee_detail = "\n".join(
                _("- %(article)s (modifiée le %(date)s)",
                  article=article.display_name,
                  date=fields.Datetime.context_timestamp(
                      lot, date).strftime("%d/%m/%Y %H:%M"))
                for article, date in sorted(
                    modifiees.items(), key=lambda c: c[0].display_name)
            ) or False

    # ------------------------------------------------------------------
    # Reprendre les nomenclatures de debit dans le besoin matiere
    # ------------------------------------------------------------------
    #: En deca, l'ecart ne vaut pas qu'on touche a une ligne : un centimetre
    #: par article sur des barres de six metres, c'est du bruit de
    #: conversion. Le seuil compte depuis que la reprise est AUTOMATIQUE a la
    #: generation des OF : sous ce bruit, un lot dont rien n'a change ne doit
    #: ni voir ses lignes reecrites, ni recevoir un message dans son fil.
    TOLERANCE_METRE = 0.01

    of_debit_actif = fields.Boolean(
        string="OF de débit actif",
        compute="_compute_of_debit_actif",
        help="Un OF de débit ni terminé ni annulé existe : ses composants "
        "sont figés, le besoin matière ne se reprend plus.",
    )

    @api.depends("production_ids.lot_production_type", "production_ids.state")
    def _compute_of_debit_actif(self):
        """Pour la vue seulement — le bouton s'affiche tant qu'il sert.

        Non stocke : il se lit sur les ordres, qui portent deja l'etat, et
        l'export Power BI lit le lot colonne par colonne.
        """
        for lot in self:
            lot.of_debit_actif = bool(lot._of_debit_actif())

    def action_reprendre_nomenclatures_debit(self):
        """Reporte les nomenclatures de debit dans le besoin matiere du lot.

        CE QUE CE BOUTON REPARE. L'OF de debit ne lit pas les nomenclatures
        « -DEB » : il consomme les barres du besoin matiere, ecrit a l'import
        depuis le plan de coupe. Corriger une nomenclature apres coup ne
        change donc rien — ni a l'OF, ni aux achats qui en naissent. Ce
        bouton fait le report, et il est le seul endroit ou les deux se
        rencontrent.

        ON RAISONNE EN METRES, ON ECRIT EN BARRES. Le besoin de la
        nomenclature se mesure en metres ; le besoin matiere se commande en
        barres. L'ecart est donc converti par la longueur de barre de la
        ligne — celle que le pricer a optimisee —, a defaut par celle de la
        fiche article.

        ON N'ENLEVE QUE DES BARRES ENTIERES LIBEREES. Un ecart negatif de
        trois metres sur une barre de six n'en libere aucune : le plan de
        coupe du pricer reste valable, et retirer la barre laisserait la
        scie sans matiere. D'ou l'arrondi au-dessus pour ce qu'on ajoute, et
        en dessous pour ce qu'on retire.
        """
        self.ensure_one()
        if self.state in ("done", "cancel"):
            raise UserError(_(
                "Le lot %s est terminé ou annulé : son besoin matière ne se "
                "reprend plus.", self.display_name))
        debit = self._of_debit_actif()
        if debit:
            raise UserError(_(
                "L'OF de débit %s existe déjà : annulez les OF du lot pour "
                "reprendre le besoin matière.", debit.display_name))
        self._reprendre_nomenclatures_debit()
        return True

    def _reprendre_nomenclatures_debit(self):
        """Le report lui-meme, SANS jamais lever. Rend (rapport, refus).

        Separe du bouton pour que « Generer les OF » puisse l'appeler : un
        geste qui prepare la production ne doit pas echouer sur une
        nomenclature illisible, il doit faire ce qu'il peut et le dire.

        Les gardes — lot vivant, pas d'OF de debit actif — restent chez
        l'appelant : le bouton les signale a l'utilisateur, la generation
        se contente de passer son tour.
        """
        self.ensure_one()
        besoin, refus = self._besoin_des_nomenclatures_debit()
        rapport, refus_barres = self._appliquer_besoin_nomenclatures(
            besoin, mesurable=not refus)
        refus = refus + refus_barres

        self.date_besoin_matiere = fields.Datetime.now()
        # LE SILENCE QUAND RIEN NE BOUGE. La reprise tourne desormais a
        # chaque generation d'OF : poster un message « rien a changer » a
        # chaque fois noierait le fil du lot, et on cesserait de le lire.
        if rapport or refus:
            self._rendre_compte_reprise(rapport, refus)
        return rapport, refus

    def _nomenclature_debit_lisible(self, article):
        """L'ensemble debite a-t-il une nomenclature qui DIT quelque chose ?

        Une nomenclature absente, archivee ou sans lignes ne dit pas « ce
        profile n'est plus requis » : elle ne dit rien. La distinction est
        tout le sujet du refus qui suit — cf. _besoin_des_nomenclatures_debit.
        """
        self.ensure_one()
        bom = self.env["mrp.bom"]._bom_find(
            article, company_id=self.company_id.id, bom_type="normal"
        ).get(article)
        return bool(bom and bom.bom_line_ids)

    def _besoin_des_nomenclatures_debit(self):
        """``({article: metres}, [lignes non mesurables])`` pour tout le lot.

        UNE NOMENCLATURE QUI MANQUE N'EST PAS UNE NOMENCLATURE VIDE. Les deux
        rendaient jusqu'ici le meme resultat -- aucun metre --, et le silence
        valait alors « ces profiles ont ete retires », donc leur retrait du
        besoin matiere. Un lot dont AUCUNE menuiserie n'a de nomenclature de
        debit perdait ainsi tout son besoin matiere, et son OF de debit
        naissait sans une barre. Depuis que la reprise tourne a chaque
        « Generer les OF », il suffisait du bouton pour le vider.

        Trois cas donnent ce silence, et aucun ne vaut un retrait : le lot
        saisi a la main, ou importe avant que le lien vers l'ensemble debite
        n'existe (le meme repli qu'on trouve dans _generate_debit_order) ; la
        nomenclature supprimee ou archivee par erreur ; et la ligne Chantier,
        ou la menuiserie ne fabrique plus rien et ou c'est l'affaire qui
        porte la nomenclature.

        On les NOMME donc en refus, ce qui coupe les retraits sans arreter la
        reprise des quantites. Meme arbitrage que pour une ligne illisible :
        entre retirer a tort et laisser en trop, on laisse -- une barre en
        trop se voit au magasin, une barre manquante arrete la scie.
        """
        self.ensure_one()
        besoin, refus = {}, []
        for ligne in self.line_ids:
            if not ligne.product_qty:
                continue
            article = ligne.product_debit_id
            if not article:
                refus.append(_(
                    "%(menuiserie)s : aucun ensemble débité ne lui est "
                    "rattaché, il n'y a pas de nomenclature à lire.",
                    menuiserie=ligne.product_id.display_name or _("ligne")))
                continue
            if not self._nomenclature_debit_lisible(article):
                refus.append(_(
                    "%(ensemble)s : aucune nomenclature de débit active, ou "
                    "elle est vide. Rien n'en est déduit.",
                    ensemble=article.display_name))
                continue
            mesures, non_mesurables, par_unite = (
                self._metres_par_article_de_profile(article))
            for nom in non_mesurables:
                refus.append(_(
                    "%(ensemble)s : la ligne « %(ligne)s » ne se laisse pas "
                    "mesurer en mètres, elle est ignorée.",
                    ensemble=article.display_name, ligne=nom))
            facteur = ligne.product_qty / (par_unite or 1.0)
            for profile, metres in mesures.items():
                besoin[profile] = besoin.get(profile, 0.0) + metres * facteur
        return besoin, refus

    @api.model
    def _barres_pour(self, metres, longueur):
        """Combien de barres de ``longueur`` pour couvrir ``metres``.

        Au-dessus, et en entier : une demi-barre ne se commande pas. Le
        1e-6 evite qu'un quotient exactement rond — 19,50 m en barres de
        6,50 — ne monte d'une barre sur un bruit de flottant. Meme motif
        que la scission des achats partages (_scinder_une_ligne_achat).
        """
        if longueur <= 0:
            return 0.0
        return float(math.ceil(metres / longueur - 1e-6))

    def _appliquer_besoin_nomenclatures(self, besoin, mesurable=True):
        """Ecrit l'ecart dans le besoin matiere. Rend (rapport, refus).

        ``mesurable`` dit si TOUTES les nomenclatures du lot ont pu etre
        lues. Quand l'une resiste, on ne retire rien : voir plus bas.
        """
        self.ensure_one()
        Ligne = self.env["fma.lot.material.line"]
        par_article = {l.product_id: l for l in self.material_line_ids}
        rapport, refus = [], []

        for profile, metres in sorted(
                besoin.items(), key=lambda c: c[0].display_name or ""):
            ligne = par_article.get(profile)
            importe = ligne.debit_length if ligne else 0.0
            ecart = metres - importe
            if abs(ecart) < self.TOLERANCE_METRE:
                continue

            longueur = (ligne.bar_length if ligne else 0.0) or (
                profile.x_studio_longueur_m
                if "x_studio_longueur_m" in profile._fields else 0.0) or 0.0
            if not longueur:
                refus.append(_(
                    "%(article)s : longueur de barre inconnue, ni sur la "
                    "ligne de besoin ni sur la fiche article. Rien n'a été "
                    "modifié.", article=profile.display_name))
                continue

            # LE NOMBRE DE BARRES SE RECALCULE SUR LE TOTAL, jamais par
            # increment. On ajoutait a ce qu'on avait les barres qu'il
            # fallait pour l'ECART seul, sans regarder ce qui restait de
            # libre dans la derniere barre deja comptee : 13 m tiennent dans
            # 3 barres de 6,50 m — 19,50 m de capacite —, et les 2,30 m de
            # plus en reclamaient une quatrieme alors que la troisieme etait
            # a peine entamee. Sur A24-01-00211/1, 15,30 m ressortaient en
            # 4 barres quand LOGIKAL en annonce 3. Le meme travers jouait a
            # la baisse, par barres entieres liberees.
            #
            # LE PLAN DE COUPE DU PRICER N'EST PAS PERDU POUR AUTANT. Il
            # peut demander plus que le quotient — la chute que le nesting
            # laisse —, et c'est pourquoi on ne touche la ligne QUE lorsque
            # l'ecart depasse la tolerance : un lot dont la nomenclature n'a
            # pas bouge garde ses barres telles que le pricer les a posees.
            # Des qu'elle bouge, en revanche, ce plan ne vaut plus, et le
            # quotient est la seule mesure dont on dispose.
            barres = self._barres_pour(metres, longueur)
            if not ligne:
                avant = 0.0
                ligne = Ligne.create({
                    "lot_id": self.id,
                    "product_id": profile.id,
                    "product_qty": barres,
                    "product_uom_id": profile.uom_id.id,
                    "bar_length": longueur,
                    "note": "Ajouté depuis la nomenclature de débit",
                })
            else:
                avant = ligne.product_qty
                ligne.product_qty = barres

            ligne.debit_length = metres
            rapport.append(_(
                "%(article)s : %(bav)s → %(bap)s barre(s), "
                "%(mav).3f → %(map).3f m",
                article=profile.display_name,
                bav=avant, bap=barres, mav=importe, map=metres))

        # LES PROFILES RETIRES DES NOMENCLATURES.
        #
        # La boucle ci-dessus ne parcourt que ce que les nomenclatures
        # DISENT. Un profile qu'on en a retire n'y figure plus : ses barres
        # restaient donc au besoin matiere, et de la dans l'OF de debit et
        # dans les achats. Constate sur A24-01-00212/2 — CZ20007 et FZ16561
        # supprimes des nomenclatures, toujours commandes.
        #
        # ON NE RETIRE RIEN TANT QU'UNE NOMENCLATURE N'A PAS ETE LUE. Un
        # article absent de `besoin` peut l'etre parce qu'on n'a pas su lire
        # sa ligne, ou parce que la nomenclature elle-meme manque -- et non
        # parce qu'on l'a supprime. Entre retirer a tort et laisser en trop,
        # on laisse : une barre en trop se voit au magasin, une barre
        # manquante arrete la scie.
        if not mesurable:
            refus.append(_(
                "Retraits non faits : toutes les nomenclatures de débit du "
                "lot n'ont pas pu être lues. Un profilé absent peut l'être "
                "faute de lecture, et non parce qu'il a été supprimé."))
            return rapport, refus

        # SEULES LES LIGNES QUI VIENNENT DE L'IMPORT. Une ligne ajoutee a la
        # main n'a pas de debit_length : personne ne l'a deduite d'un plan de
        # coupe, et ce n'est pas a nous de la defaire.
        #
        # LA LIGNE PART ENTIEREMENT. On retranchait jusqu'ici les barres
        # ENTIERES que les metres rendus liberaient, et la barre entamee
        # restait. C'est juste quand une nomenclature RACCOURCIT -- la scie a
        # toujours besoin de cette barre. Ce ne l'est pas quand le profile est
        # RETIRE : il ne figure plus a aucun plan de coupe, donc plus rien ne
        # sera coupe dedans. Sur A24-01-00212/2, CZ20007 et FZ16561 gardaient
        # ainsi une barre chacun, achetee pour rien, parce que leurs metres ne
        # tombaient pas juste sur la longueur de barre.
        #
        # La longueur de barre n'entre donc plus en jeu ici : il n'y a plus
        # rien a mesurer pour retirer, et plus de refus possible.
        retires = self.material_line_ids.filtered(
            lambda l: l.product_id not in besoin and l.debit_length > 0)
        for ligne in retires:
            rapport.append(_(
                "%(article)s : retiré des nomenclatures, ses %(bav)s "
                "barre(s) quittent le besoin matière",
                article=ligne.product_id.display_name,
                bav=ligne.product_qty))
        retires.unlink()
        return rapport, refus

    def _rendre_compte_reprise(self, rapport, refus):
        """Dit dans le fil du lot ce qui a bouge, et ce qui n'a pas pu."""
        self.ensure_one()
        corps = []
        if rapport:
            corps.append(_(
                "<b>Besoin matière repris des nomenclatures de débit</b> — "
                "%(nb)s article(s) :<br/>%(liste)s",
                nb=len(rapport), liste="<br/>".join(rapport)))
        else:
            corps.append(_(
                "<b>Besoin matière repris des nomenclatures de débit</b> : "
                "aucune quantité n'a changé."))
        if refus:
            corps.append(_(
                "<br/><b>Non repris</b> :<br/>%s", "<br/>".join(refus)))
        self.message_post(body="".join(corps))

    def action_generate_orders(self):
        """Reprend les nomenclatures de debit, puis genere.

        LE METIER TRAVAILLE AINSI : on corrige les nomenclatures de debit,
        puis on clique sur « Generer les OF ». Le bouton intermediaire etait
        une etape de plus, et le blocage qui l'imposait reposait sur une
        DETECTION PAR DATES — la date du besoin matiere contre celle des
        nomenclatures — qui se trompe sur les lots migres : leur date a ete
        posee au write_date, qu'une ecriture ulterieure repousse apres la
        modification. On ne bloquait donc pas ceux qui en avaient le plus
        besoin, et on bloquait les autres pour rien.

        On reprend desormais SYSTEMATIQUEMENT, juste avant de generer. La
        reprise compare les nomenclatures au besoin matiere lui-meme, pas
        des horodatages : elle est juste quelle que soit la date. Et elle ne
        touche rien ni ne dit rien quand rien n'a change — cf. la tolerance
        d'un centimetre.

        UN LOT QUI A DEJA SON OF DE DEBIT EST LAISSE TEL QUEL : ses
        composants sont figes, le besoin matiere ne les atteint plus. On
        relance souvent ce bouton pour un assemblage ajoute.

        UNE NOMENCLATURE ILLISIBLE N'ARRETE PAS LA GENERATION. La reprise
        ne retire alors rien, le dit dans le fil du lot, et on continue :
        refuser de produire pour une ligne qu'on ne sait pas mesurer serait
        hors de proportion.
        """
        for lot in self:
            if lot.state in ("done", "cancel"):
                continue
            if lot._of_debit_actif():
                continue
            lot._reprendre_nomenclatures_debit()
        return super().action_generate_orders()
