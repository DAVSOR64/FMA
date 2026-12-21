# -*- coding: utf-8 -*-
"""Rattachement d'un lot Odoo au lot du pricer, et suivi des manques d'import."""
import base64
import logging
import math
import os
import tempfile
from datetime import timedelta

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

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
            lot._fma_note(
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
            # MESSAGES COUPES (21/12/2026) : le bandeau « nomenclature de
            # debit modifiee » part avec les notes de lot. « import_incomplete »
            # reste, lui : c'est un MANQUE D'IMPORT, pas un message de lot —
            # sans lui, le deviseur ne verrait plus ce que l'import n'a pas su
            # lire.
            if not lot._fma_messages_actifs():
                lot.debit_bom_modifiee = False
                lot.debit_bom_modifiee_detail = False
                continue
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
    # Ajuster le besoin matiere de l'ecart des nomenclatures de debit
    # ------------------------------------------------------------------
    #: PLUS DE SEUIL A REGLER, ou presque. On comparait les metres des
    #: nomenclatures aux metres de LOGIKAL : deux mesures qui ne tombent
    #: jamais exactement juste, d'ou un seuil d'un centimetre par article
    #: pour absorber l'arrondi -- franchi par le seul arrondi des
    #: nomenclatures, ce qui faisait passer un lot intact pour un lot
    #: modifie. La nomenclature est desormais comparee A ELLE-MEME, dans
    #: l'etat ou l'import l'a trouvee : l'ecart d'un lot auquel personne n'a
    #: touche est exactement zero. Il ne reste a absorber que le bruit du
    #: flottant, d'ou le millimetre.
    SEUIL_ECART_METRE = 0.001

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

    of_debit_sous_logikal = fields.Boolean(
        string="OF de débit sous LOGIKAL",
        compute="_compute_of_debit_sous_logikal",
        help="L'OF de débit vivant consomme moins de barres que le plan de "
        "coupe LOGIKAL pour au moins un profilé.",
    )

    @api.depends("production_ids.state",
                 "production_ids.move_raw_ids.product_uom_qty",
                 "material_line_ids.pricer_qty")
    def _compute_of_debit_sous_logikal(self):
        """Non stocke : pour la vue seulement, comme of_debit_actif."""
        for lot in self:
            debit = lot._of_debit_actif()
            lot.of_debit_sous_logikal = bool(debit) and any(
                ligne.pricer_qty
                and lot._barres_dans_of(debit, ligne) + 1e-6 < ligne.pricer_qty
                for ligne in lot.material_line_ids)

    def _barres_dans_of(self, production, ligne):
        """Ce que l'OF consomme de l'article de la ligne, dans son unite."""
        total = 0.0
        for move in production.move_raw_ids.filtered(
                lambda m: m.product_id == ligne.product_id
                and m.state != "cancel"):
            total += move.product_uom._compute_quantity(
                move.product_uom_qty, ligne.product_uom_id, round=False)
        return total

    def action_aligner_of_debit(self):
        """Remet l'OF de debit vivant au niveau du plan de coupe LOGIKAL.

        POUR LES LOTS DONT L'OF EST SORTI AVEC DES BARRES EN MOINS. Du 02 au
        09/12/2026, la reprise des nomenclatures a recalcule le besoin
        matiere au quotient ; les OF generes alors consomment ce chiffre
        (A26-03-01194/1 : 10 barres de TGY1202 pour 12). La migration
        1.60.19 a remis la base LOGIKAL sans toucher a ces OF : c'est ici
        qu'un humain decide de les completer.

        CE QUE LE BOUTON FAIT. Il recalcule le besoin matiere par la regle
        du lot — base LOGIKAL, plus l'ecart reel des nomenclatures —, puis
        ajoute a l'OF, pour chaque profile, un composant pour la DIFFERENCE.
        C'est le chemin d'un composant ajoute a la main dans l'onglet
        Composants : Odoo le confirme et lance son approvisionnement (MTO),
        et _apres_ajout_composant le range dans la sortie du lot. Une
        commande fournisseur deja confirmee n'est pas modifiee par Odoo : la
        difference part dans une nouvelle demande de prix.

        IL NE RETIRE RIEN. Une barre en trop se voit au magasin ; retirer
        d'un OF deja lance pourrait defaire un achat parti.

        IL REFUSE UN OF DEMARRE : des barres sont peut-etre deja coupees,
        et seul l'atelier sait ce qui manque vraiment.

        Toute modification de cette regle passe d'abord par
        docs/pilotage/regle-barres-lot.md et par les tests des cas reels.
        """
        self.ensure_one()
        debit = self._of_debit_actif()
        if not debit:
            raise UserError(_(
                "Le lot %s n'a pas d'OF de débit vivant : « Générer les OF » "
                "reprend directement les barres LOGIKAL.", self.display_name))

        self._rafraichir_base_logikal()
        besoin, refus = self._besoin_des_nomenclatures_debit()
        rapport, refus_plan = self._appliquer_besoin_nomenclatures(
            besoin, mesurable=not refus)

        manques = []
        for ligne in self.material_line_ids:
            dans_of = self._barres_dans_of(debit, ligne)
            if ligne.product_qty > dans_of + 1e-6:
                manques.append((ligne, dans_of, ligne.product_qty - dans_of))
        if not manques:
            if rapport or refus or refus_plan:
                self._rendre_compte_reprise(rapport, refus + refus_plan)
            raise UserError(_(
                "L'OF de débit %s consomme déjà toutes les barres du besoin "
                "matière : rien à ajouter.", debit.display_name))

        demarre = debit.workorder_ids.filtered(
            lambda w: w.state in ("progress", "done")) or \
            debit.move_raw_ids.filtered(
                lambda m: m.state == "done" or m.picked)
        if demarre:
            raise UserError(_(
                "L'OF de débit %(of)s a démarré : des barres sont peut-être "
                "déjà coupées. Complétez à la main, avec l'atelier :\n%(liste)s",
                of=debit.display_name,
                liste="\n".join(
                    "- %s : %s dans l'OF, %s attendues"
                    % (l.product_id.display_name, d, l.product_qty)
                    for l, d, _x in manques)))

        debit.write({"move_raw_ids": [
            (0, 0, debit._lot_move_vals(
                ligne.product_id, manque, ligne.product_uom_id))
            for ligne, _d, manque in manques]})

        lignes = "".join(
            "<tr><td>%s</td><td class='text-end'>%s</td>"
            "<td class='text-end'><b>%s</b></td></tr>" % (
                ligne.product_id.display_name, dans_of, ligne.product_qty)
            for ligne, dans_of, _m in manques)
        corps = _(
            "<b>OF de débit remis au niveau LOGIKAL</b><br/>La différence "
            "part en approvisionnement. Une commande fournisseur déjà "
            "confirmée n'est pas modifiée : vérifiez la nouvelle demande de "
            "prix.<table class='table table-sm'><thead><tr><th>Article</th>"
            "<th class='text-end'>Avant</th><th class='text-end'>Après</th>"
            "</tr></thead><tbody>%s</tbody></table>", lignes)
        self._fma_note(body=Markup(corps))
        debit._fma_note(body=Markup(corps))
        return True

    def action_comparer_nomenclatures_debit(self):
        """Montre ce que la generation ferait du besoin matiere. N'ECRIT RIEN.

        CE BOUTON A CHANGE DE METIER le 09/12/2026. Il reprenait les
        nomenclatures — il ecrivait —, a une epoque ou la reprise ne tournait
        pas d'elle-meme. Elle tourne desormais a chaque « Generer les OF », et
        ce qui manquait au metier n'etait plus un second bouton pour ecrire,
        mais un moyen de VOIR avant : combien de barres LOGIKAL a donnees,
        combien de metres la nomenclature a bouge, et ce que ca fera.

        Le calcul est celui de la generation, au mot pres — meme methode. Ce
        que ce tableau annonce est donc exactement ce qui se passera.
        """
        self.ensure_one()
        if self.state in ("done", "cancel"):
            raise UserError(_(
                "Le lot %s est terminé ou annulé : son besoin matière ne "
                "bouge plus.", self.display_name))
        debit = self._of_debit_actif()
        if debit:
            raise UserError(_(
                "L'OF de débit %s existe déjà : ses composants sont figés, "
                "le besoin matière ne sera plus ajusté.", debit.display_name))

        besoin, refus = self._besoin_des_nomenclatures_debit()
        plan, refus_plan = self._plan_ajustement_barres(
            besoin, mesurable=not refus)
        self._rendre_compte_comparaison(plan, refus + refus_plan)
        return True

    def action_reprendre_nomenclatures_debit(self):
        """Ancien nom du bouton, garde pour les references deja en base.

        Il COMPARE desormais, il n'ecrit plus : c'est « Generer les OF » qui
        ajuste. Un bouton qui ecrivait sous ce nom-la n'a plus de raison
        d'etre, et en garder un ferait deux chemins d'ecriture pour une seule
        regle.
        """
        return self.action_comparer_nomenclatures_debit()

    def _rendre_compte_comparaison(self, plan, refus):
        """Poste le tableau de ce qui va changer, ou dit que rien ne bouge."""
        self.ensure_one()
        corps = []
        if plan:
            lignes = []
            for etape in plan:
                lignes.append(
                    "<tr>"
                    "<td>%(article)s</td>"
                    "<td class='text-end'>%(base)s</td>"
                    "<td class='text-end'>%(ecart)+.3f</td>"
                    "<td class='text-end'><b>%(apres)s</b></td>"
                    "</tr>" % {
                        "article": etape["product"].display_name or "",
                        "base": etape["base"],
                        "ecart": etape["ecart"],
                        "apres": (_("ligne retirée")
                                  if etape["geste"] in ("retire", "solde")
                                  else etape["barres_apres"]),
                    })
            corps.append(_(
                "<b>Comparaison aux nomenclatures de débit</b> — %(nb)s "
                "article(s) seront ajustés à la génération des OF :"
                "<table class='table table-sm'><thead><tr>"
                "<th>Article</th><th class='text-end'>Barres LOGIKAL</th>"
                "<th class='text-end'>Écart nomenclature (m)</th>"
                "<th class='text-end'>Barres après ajustement</th>"
                "</tr></thead><tbody>%(lignes)s</tbody></table>",
                nb=len(plan), lignes="".join(lignes)))
        else:
            corps.append(_(
                "<b>Comparaison aux nomenclatures de débit</b> : aucune "
                "nomenclature n'a bougé depuis l'import, le besoin matière "
                "ne sera pas touché."))
        if refus:
            corps.append(_(
                "<br/><b>Non mesuré</b> :<br/>%s", "<br/>".join(refus)))
        self._fma_note(body=Markup("".join(corps)))

    def _reprendre_nomenclatures_debit(self):
        """L'ajustement lui-meme, SANS jamais lever. Rend (rapport, refus).

        Appele par « Generer les OF », et par lui seul : un geste qui prepare
        la production ne doit pas echouer sur une nomenclature illisible, il
        doit faire ce qu'il peut et le dire.

        Les gardes — lot vivant, pas d'OF de debit actif — restent chez
        l'appelant : la generation se contente de passer son tour.
        """
        self.ensure_one()
        besoin, refus = self._besoin_des_nomenclatures_debit()
        rapport, refus_barres = self._appliquer_besoin_nomenclatures(
            besoin, mesurable=not refus)
        refus = refus + refus_barres

        self.date_besoin_matiere = fields.Datetime.now()
        # LE SILENCE QUAND RIEN NE BOUGE. L'ajustement tourne a chaque
        # generation d'OF : poster un message « rien a changer » a chaque
        # fois noierait le fil du lot, et on cesserait de le lire. Et il ne
        # bouge RIEN sur un lot dont aucune nomenclature n'a ete touchee --
        # l'ecart y est exactement zero, et non « sous le seuil ».
        if rapport or refus:
            self._rendre_compte_reprise(rapport, refus)
        return rapport, refus

    def _figer_repere_nomenclatures(self):
        """Fige le REPERE : ce que les nomenclatures de debit demandent, ici
        et maintenant.

        Appele par l'import, juste apres l'ecriture du besoin matiere. Tant
        que personne ne touche a une nomenclature, l'ecart mesure plus tard
        est exactement zero -- pas d'arrondi a absorber, pas de date a
        comparer, pas de seuil a regler. C'est tout l'interet de comparer la
        nomenclature a elle-meme plutot qu'au plan de coupe de LOGIKAL.

        UNE NOMENCLATURE ILLISIBLE N'EMPECHE PAS DE FIGER. On ecrit les
        metres qu'on a su lire et on NOMME les autres dans le fil : le
        repere d'un profile qu'on n'a pas su mesurer restera a zero, et le
        premier ajustement le signalera comme un ajout. Mieux vaut cela
        qu'un import qui tombe.

        Zero pour une ligne dont le profile n'est dans aucune nomenclature :
        c'est la verite de la mesure, et c'est aussi ce qui fait qu'un
        profile absent des nomenclatures sera traite comme un retrait.
        """
        for lot in self:
            besoin, refus = lot._besoin_des_nomenclatures_debit()
            # sudo : donnee derivee du fichier, que le commercial qui importe
            # n'a pas le droit d'ecrire (cf. _sync_lot_materials).
            for ligne in lot.material_line_ids.sudo():
                ligne.bom_debit_length_import = besoin.get(
                    ligne.product_id, 0.0)
            if refus:
                lot._fma_note(body=_(
                    "<b>Repère des nomenclatures de débit</b> — tout n'a pas "
                    "pu être mesuré :<br/>%s", "<br/>".join(refus)))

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
    def _barres_au_quotient(self, metres, longueur):
        """Combien de barres de ``longueur`` pour couvrir ``metres``.

        Au-dessus, et en entier : une demi-barre ne se commande pas. Le
        1e-6 evite qu'un quotient exactement rond — 19,50 m en barres de
        6,50 — ne monte d'une barre sur un bruit de flottant. Meme motif
        que la scission des achats partages (_scinder_une_ligne_achat).

        CE N'EST PLUS LA MESURE PRINCIPALE. Le nombre de barres d'un lot
        vient du plan de coupe de LOGIKAL, qui sait grouper les coupes ; le
        quotient ignore ce groupement et demande donc parfois une barre de
        plus. Il ne sert qu'a deux endroits : convertir l'ECART d'une
        nomenclature en barres, et compter un profile que LOGIKAL n'a jamais
        vu. cf. docs/pilotage/regle-barres-lot.md
        """
        if longueur <= 0:
            return 0.0
        return float(math.ceil(metres / longueur - 1e-6))

    @api.model
    def _barres_liberees(self, metres, longueur):
        """Combien de barres ENTIERES ``metres`` rendus liberent.

        En dessous : trois metres rendus sur une barre de six n'en liberent
        aucune, la scie a toujours besoin de cette barre-la.
        """
        if longueur <= 0:
            return 0.0
        return float(math.floor(metres / longueur + 1e-6))

    def _plan_ajustement_barres(self, besoin, mesurable=True):
        """Ce que l'ajustement ferait du besoin matiere. Rend (plan, refus).

        N'ECRIT RIEN : le bouton « Comparer aux nomenclatures de débit »
        montre ce plan, « Generer les OF » l'applique. Un seul calcul pour
        les deux, donc ce que le metier lit est exactement ce qui se fera.

        LA REGLE, EN QUATRE LIGNES (cf. docs/pilotage/regle-barres-lot.md) :

        * la BASE est le plan de coupe de LOGIKAL — ``pricer_qty`` —, et le
          calcul en repart toujours. Il ne lit jamais la quantite courante :
          c'est ce qui le rend rejouable a l'identique ;
        * l'AJUSTEMENT ne porte que sur l'ECART de la nomenclature par
          rapport a elle-meme, telle que l'import l'a trouvee
          (``bom_debit_length_import``). Zero quand personne n'y a touche ;
        * a la hausse, l'ecart est converti en barres AU-DESSUS : deux
          metres de plus sur une barre de six en coutent une ;
        * a la baisse, on ne rend que des barres ENTIERES liberees, sans
          jamais descendre sous ce que les metres restants exigent.

        CE QU'ON REMPLACE. On comparait les metres des nomenclatures aux
        metres de LOGIKAL, et on recalculait TOUTES les barres au quotient.
        Deux mesures qui ne tombent jamais exactement juste, et un plan de
        coupe qui sait grouper les coupes la ou le quotient l'ignore : sur
        A26-03-01194/1, l'arrondi des nomenclatures a suffi pour que
        12 barres de TGY1202 deviennent 10, et 6 de TGY1208 deviennent 5.
        Personne n'avait touche a ces nomenclatures.

        CE QU'ON ACCEPTE EN ECHANGE (decision du 09/12/2026) : un ajout de
        metres peut couter une barre de plus que ce que LOGIKAL aurait
        trouve en refaisant son plan de coupe. 13 m dans 3 barres de 6,50 m
        puis 2,30 m de plus : on en compte 4, LOGIKAL en donnerait 3. Pour
        un plan exact, on corrige dans LOGIKAL et on redepose le fichier.
        """
        self.ensure_one()
        par_article = {l.product_id: l for l in self.material_line_ids}
        plan, refus = [], []

        for profile, metres in sorted(
                besoin.items(), key=lambda c: c[0].display_name or ""):
            ligne = par_article.get(profile)
            longueur = (ligne.bar_length if ligne else 0.0) or (
                profile.x_studio_longueur_m
                if "x_studio_longueur_m" in profile._fields else 0.0) or 0.0

            if ligne:
                # SANS REPERE, ON NE COMPARE RIEN. Une ligne qui vient de
                # LOGIKAL mais dont le repere n'a jamais ete pris — un lot
                # que la migration du 09/12/2026 n'a pas vu, une ligne creee
                # entre la livraison du code et cette migration — serait lue
                # comme un profile dont la nomenclature vient d'apparaitre :
                # l'ecart vaudrait TOUS ses metres, et les barres
                # doubleraient. On le dit et on passe.
                if (not ligne.bom_debit_length_import
                        and ligne.pricer_debit_length):
                    refus.append(_(
                        "%(article)s : le repère des nomenclatures n'a jamais "
                        "été pris sur cette ligne. Rien n'a été ajusté — "
                        "redéposez le fichier du lot pour le reprendre.",
                        article=profile.display_name))
                    # Sans repere, pas d'ajustement — mais la base LOGIKAL,
                    # elle, est connue : on la remet si la ligne s'en est
                    # ecartee.
                    retabli = self._etape_retablir_logikal(ligne)
                    if retabli:
                        plan.append(retabli)
                    continue
                ecart = metres - ligne.bom_debit_length_import
                if abs(ecart) < self.SEUIL_ECART_METRE:
                    # LOGIKAL DIT 12, ODOO MET 12. La nomenclature n'a pas
                    # bouge depuis l'import : le besoin matiere est le plan
                    # de coupe, et rien d'autre. On ne laisse donc pas la
                    # quantite du moment — elle a pu etre recalculee a tort
                    # (02-09/12/2026 : A26-03-01194/1 a 10 barres pour 12),
                    # et c'est en la laissant que supprimer puis regenerer
                    # les OF redonnait 10. On remet la base.
                    retabli = self._etape_retablir_logikal(ligne)
                    if retabli:
                        plan.append(retabli)
                    continue
                if not longueur:
                    refus.append(_(
                        "%(article)s : longueur de barre inconnue, ni sur la "
                        "ligne de besoin ni sur la fiche article. Rien n'a "
                        "été modifié.", article=profile.display_name))
                    continue
                # LA BASE EST CELLE DE LOGIKAL. Le repli sur la quantite
                # courante ne sert qu'a deux cas : les lots anterieurs au
                # 09/12/2026, dont pricer_qty n'a jamais ete ecrit, et les
                # lignes qu'un ajustement precedent a creees, pour
                # lesquelles LOGIKAL n'a jamais rien dit.
                base = ligne.pricer_qty or ligne.product_qty
                metres_apres = ligne.pricer_debit_length + ecart
                if ecart > 0:
                    barres = base + self._barres_au_quotient(ecart, longueur)
                else:
                    barres = max(
                        base - self._barres_liberees(-ecart, longueur),
                        # LE MINIMUM PHYSIQUE : ce qu'il reste a couper doit
                        # tenir dans ce qu'on garde. Une nomenclature qui
                        # fond de moitie libere des barres entieres, mais
                        # pas au point de laisser la scie a sec.
                        self._barres_au_quotient(metres_apres, longueur),
                        0.0)
                # LE BESOIN TOMBE A ZERO : LA LIGNE SORT, elle ne s'ecrit
                # pas a zero. Une quantite nulle est refusee par la
                # contrainte du besoin matiere (product_qty > 0), et la
                # generation des OF tomberait avec elle. Le cas existe sur un
                # lot dont le repere etait plus gros que le plan de coupe —
                # une nomenclature qui comptait plus de metres que LOGIKAL —
                # et dont la nomenclature fond ensuite.
                if barres <= 0 or metres_apres <= 0:
                    plan.append({
                        "product": profile,
                        "ligne": ligne,
                        "geste": "solde",
                        "base": base,
                        "ecart": ecart,
                        "barres_avant": ligne.product_qty,
                        "barres_apres": 0.0,
                        "metres_avant": ligne.debit_length,
                        "metres_apres": 0.0,
                    })
                    continue
                plan.append({
                    "product": profile,
                    "ligne": ligne,
                    "geste": "ajuste",
                    "base": base,
                    "ecart": ecart,
                    "barres_avant": ligne.product_qty,
                    "barres_apres": barres,
                    "metres_avant": ligne.debit_length,
                    "metres_apres": metres_apres,
                })
                continue

            # UN PROFILE QUE LOGIKAL N'A JAMAIS VU. Pas de base, pas de plan
            # de coupe : le quotient est la seule mesure dont on dispose.
            #
            # Zero metre n'ouvre pas de ligne : une nomenclature qui porte un
            # profile a la quantite nulle ne demande rien, et une ligne de
            # besoin a zero barre serait refusee par la contrainte.
            if metres <= 0:
                continue
            if not longueur:
                refus.append(_(
                    "%(article)s : ajouté aux nomenclatures, mais sa longueur "
                    "de barre est inconnue. Rien n'a été ajouté au besoin "
                    "matière.", article=profile.display_name))
                continue
            plan.append({
                "product": profile,
                "ligne": False,
                "geste": "ajoute",
                "base": 0.0,
                "ecart": metres,
                "barres_avant": 0.0,
                "barres_apres": self._barres_au_quotient(metres, longueur),
                "metres_avant": 0.0,
                "metres_apres": metres,
                "longueur": longueur,
            })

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
            # Ce qu'on ne sait pas mesurer garde le plan de coupe LOGIKAL.
            for ligne in self.material_line_ids.filtered(
                    lambda l: l.product_id not in besoin):
                retabli = self._etape_retablir_logikal(ligne)
                if retabli:
                    plan.append(retabli)
            return plan, refus

        # SEULES LES LIGNES QUI VIENNENT D'UN PLAN DE COUPE. Une ligne
        # ajoutee a la main n'a pas de debit_length : personne ne l'a deduite
        # d'un plan de coupe, et ce n'est pas a nous de la defaire. On ne se
        # fie pas a pricer_qty pour cela : la migration du 09/12 l'a renseigne
        # sur TOUTES les lignes anciennes, y compris celles-la.
        #
        # LA LIGNE PART ENTIEREMENT. On retranchait jusqu'ici les barres
        # ENTIERES que les metres rendus liberaient, et la barre entamee
        # restait. C'est juste quand une nomenclature RACCOURCIT -- la scie a
        # toujours besoin de cette barre. Ce ne l'est pas quand le profile est
        # RETIRE : il ne figure plus a aucun plan de coupe, donc plus rien ne
        # sera coupe dedans.
        for ligne in self.material_line_ids.filtered(
                lambda l: l.product_id not in besoin and l.debit_length > 0):
            plan.append({
                "product": ligne.product_id,
                "ligne": ligne,
                "geste": "retire",
                "base": ligne.pricer_qty,
                "ecart": -ligne.debit_length,
                "barres_avant": ligne.product_qty,
                "barres_apres": 0.0,
                "metres_avant": ligne.debit_length,
                "metres_apres": 0.0,
            })
        return plan, refus

    # ------------------------------------------------------------------
    # LOGIKAL DIT 12, ODOO MET 12 : la base relue dans le fichier lui-meme
    # ------------------------------------------------------------------
    def _fichier_logikal(self):
        """``(connecteur, contenu)`` du dernier export LOGIKAL LISIBLE du lot.

        Le bouton « Import Pricer » garde le fichier sur un sqlite.connector,
        avec la commande cible. On les parcourt du plus recent au plus ancien
        et on garde le premier dont le contenu EST une base SQLite : un
        enregistrement peut porter un fichier vide ou absent du filestore
        (constate le 10/12 sur A26-09-04028 et d'autres), et ce n'est pas une
        raison de renoncer aux imports precedents. ``(None, b"")`` sinon.
        """
        self.ensure_one()
        commandes = self.line_ids.sale_line_id.order_id
        if not commandes:
            return None, b""
        connecteurs = self.env["sqlite.connector"].sudo().search([
            ("target_sale_order_id", "in", commandes.ids),
            ("file", "!=", False),
        ], order="id desc")
        for connecteur in connecteurs:
            try:
                contenu = base64.b64decode(connecteur.file or b"")
            except Exception:  # noqa: BLE001 — un binaire illisible se saute
                contenu = b""
            if contenu.startswith(b"SQLite format 3"):
                return connecteur, contenu
        if connecteurs:
            _logger.warning(
                "Lot %s : aucun des %s fichier(s) importe(s) n'est une base "
                "LOGIKAL lisible ; la base des barres reste celle du lot.",
                self.display_name, len(connecteurs))
        return None, b""

    def _barres_du_fichier_logikal(self, cache=None):
        """``{article: (barres, longueur m, metres coupes)}`` lus dans LOGIKAL.

        C'EST LA SEULE SOURCE QUI NE SE TROMPE PAS. Les rapports du fil, la
        quantite du jour, la base posee par une migration : tout cela a ete
        ecrit par Odoo, et Odoo s'est trompe du 02 au 09/12/2026. Le fichier,
        lui, est ce que LOGIKAL a calcule : sur A26-03-01194/1, 12 barres de
        TGY1202 bicolore et 6 de TGY1208.C9016.370.

        Meme agregation que l'import (_sync_lot_materials) : barres du lot par
        (reference, teinte), puis l'article par la meme recherche. Rien n'est
        cree. Rend {} si le fichier ou le lot n'y sont pas — l'appelant garde
        alors la base qu'il a.
        """
        self.ensure_one()
        connecteur, contenu = self._fichier_logikal()
        if not connecteur:
            return {}
        commande = connecteur.target_sale_order_id
        Engine = self.env["fma.pricer.engine"]
        cle_cache = connecteur.id
        if cache is not None and cle_cache in cache:
            devis = cache[cle_cache]
        else:
            devis = None
            poignee, chemin = tempfile.mkstemp(
                suffix=".sqlite3", prefix="fma_logikal_")
            try:
                with os.fdopen(poignee, "wb") as tmp:
                    tmp.write(contenu)
                devis = Engine.read_file(
                    chemin, source=connecteur.filename,
                    site_defaut=Engine._etiquette_site(commande))
            except Exception as erreur:  # noqa: BLE001 — pas de base, pas d'arret
                _logger.warning(
                    "Lecture du fichier LOGIKAL du lot %s : %s",
                    self.display_name, erreur)
            finally:
                try:
                    os.unlink(chemin)
                except OSError:
                    pass
            if cache is not None:
                cache[cle_cache] = devis
        if not devis:
            return {}

        cle = self.pricer_lot_key or self.logikal_ref
        lot_pivot = next(
            (l for l in devis.lots if (l.guid or l.ref) == cle
             or l.ref == self.logikal_ref), None)
        if lot_pivot is None:
            return {}

        besoin_mm = {}
        for men in lot_pivot.menuiseries:
            for coupe in men.debit:
                k = (coupe.code, coupe.color)
                besoin_mm[k] = besoin_mm.get(k, 0.0) + coupe.total_mm * men.qty
        par_cle = {}
        for barre in lot_pivot.bars:
            k = (barre.code, barre.color)
            entree = par_cle.setdefault(k, {"qty": 0.0, "bar": barre})
            entree["qty"] += barre.qty

        Engine = Engine.with_context(
            fma_site=devis.site or Engine._etiquette_site(commande),
            fma_affaire=devis.project.get("offer_no") or (commande.name or ""))
        resultat = {}
        for (code, couleur), entree in par_cle.items():
            barre = entree["bar"]
            article, _motif = Engine._find_product(
                code, couleur, _("barre du plan de coupe"),
                ref_fichier=getattr(barre, "ref_fichier", ""),
                base_code=getattr(barre, "base_code", ""),
                supplier=getattr(barre, "supplier", ""),
                code_supplier=getattr(barre, "code_supplier", ""))
            if not article:
                continue
            qty, _l, besoin = resultat.get(article, (0.0, 0.0, 0.0))
            resultat[article] = (
                qty + entree["qty"],
                (barre.length_mm or 0.0) / 1000.0,
                besoin + besoin_mm.get((code, couleur), 0.0) / 1000.0)
        return resultat

    def _rafraichir_base_logikal(self, cache=None):
        """Recopie les barres du fichier LOGIKAL dans la base des lignes.

        Ecrit pricer_qty et pricer_debit_length — jamais la quantite : c'est
        l'ajustement (« Générer les OF ») qui la remet, par la regle du lot.
        Rend la liste (article, ancienne base, base LOGIKAL) des lignes
        changees.
        """
        self.ensure_one()
        fichier = self._barres_du_fichier_logikal(cache=cache)
        changes = []
        for ligne in self.material_line_ids:
            lu = fichier.get(ligne.product_id)
            if not lu or lu[0] <= 0:
                continue
            barres, _longueur, metres = lu
            if (abs((ligne.pricer_qty or 0.0) - barres) < 1e-6
                    and abs((ligne.pricer_debit_length or 0.0) - metres) < 1e-3):
                continue
            changes.append(
                (ligne.product_id.display_name, ligne.pricer_qty, barres))
            ligne.write({"pricer_qty": barres,
                         "pricer_debit_length": metres})
        return changes

    def _etape_retablir_logikal(self, ligne):
        """L'etape qui remet une ligne au plan de coupe LOGIKAL, ou None.

        Regle de david (10/12/2026) : si LOGIKAL dit 12, Odoo met 12. Seul
        un ecart REEL de la nomenclature de debit depuis l'import change ce
        nombre — et ce cas-la est traite par l'ajustement, pas ici.

        Rien a faire si la ligne n'a pas de base (ligne ajoutee a la main ou
        depuis une nomenclature) ou si elle y est deja.
        """
        base = ligne.pricer_qty or 0.0
        if base <= 0 or abs(ligne.product_qty - base) < 1e-6:
            return None
        return {
            "product": ligne.product_id,
            "ligne": ligne,
            "geste": "retabli",
            "base": base,
            "ecart": 0.0,
            "barres_avant": ligne.product_qty,
            "barres_apres": base,
            "metres_avant": ligne.debit_length,
            "metres_apres": ligne.pricer_debit_length or ligne.debit_length,
        }

    def _appliquer_besoin_nomenclatures(self, besoin, mesurable=True):
        """Ecrit l'ajustement dans le besoin matiere. Rend (rapport, refus).

        Toute modification de cette regle passe d'abord par
        docs/pilotage/regle-barres-lot.md et par les tests des cas reels.

        ``mesurable`` dit si TOUTES les nomenclatures du lot ont pu etre
        lues. Quand l'une resiste, on ne retire rien.
        """
        self.ensure_one()
        Ligne = self.env["fma.lot.material.line"]
        plan, refus = self._plan_ajustement_barres(besoin, mesurable=mesurable)
        rapport, a_retirer = [], Ligne.browse()

        for etape in plan:
            profile = etape["product"]
            if etape["geste"] == "retire":
                a_retirer |= etape["ligne"]
                rapport.append(_(
                    "%(article)s : retiré des nomenclatures, ses %(bav)s "
                    "barre(s) quittent le besoin matière",
                    article=profile.display_name, bav=etape["barres_avant"]))
                continue
            if etape["geste"] == "solde":
                a_retirer |= etape["ligne"]
                rapport.append(_(
                    "%(article)s : la nomenclature n'en demande plus rien, "
                    "ses %(bav)s barre(s) quittent le besoin matière",
                    article=profile.display_name, bav=etape["barres_avant"]))
                continue

            if etape["geste"] == "ajoute":
                # LE REPERE EST POSE A SA VALEUR DU JOUR, et non a zero :
                # sans cela, le prochain ajustement relirait tout cet ecart
                # comme une nouvelle modification et doublerait les barres.
                # Le repere dit « ce que la nomenclature demandait quand
                # cette ligne a rejoint le besoin matiere » — pour celle-ci,
                # c'est maintenant.
                Ligne.create({
                    "lot_id": self.id,
                    "product_id": profile.id,
                    "product_qty": etape["barres_apres"],
                    "product_uom_id": profile.uom_id.id,
                    "bar_length": etape["longueur"],
                    "debit_length": etape["metres_apres"],
                    "pricer_qty": 0.0,
                    "pricer_debit_length": 0.0,
                    "bom_debit_length_import": etape["metres_apres"],
                    "note": "Ajouté depuis la nomenclature de débit",
                })
            else:
                etape["ligne"].write({
                    "product_qty": etape["barres_apres"],
                    "debit_length": etape["metres_apres"],
                })

            if etape["geste"] == "retabli":
                rapport.append(_(
                    "%(article)s : rétabli au plan de coupe LOGIKAL, "
                    "%(bav)s → %(bap)s barre(s)",
                    article=profile.display_name,
                    bav=etape["barres_avant"], bap=etape["barres_apres"]))
                continue

            rapport.append(_(
                "%(article)s : %(bav)s → %(bap)s barre(s), "
                "%(mav).3f → %(map).3f m "
                "(LOGIKAL : %(base)s, nomenclature : %(ecart)+.3f m)",
                article=profile.display_name,
                bav=etape["barres_avant"], bap=etape["barres_apres"],
                mav=etape["metres_avant"], map=etape["metres_apres"],
                base=etape["base"], ecart=etape["ecart"]))

        a_retirer.unlink()
        # LE KIT DEBIT SUIT, en Chantier : l'OF de debit nait de sa
        # nomenclature, et elle doit porter les barres qu'on vient
        # d'ajuster.
        self._fma_sync_kit_debit()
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
        self._fma_note(body=Markup("".join(corps)))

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

        On ajuste desormais SYSTEMATIQUEMENT, juste avant de generer. Et
        l'ajustement ne compare ni des horodatages ni deux mesures
        differentes : il compare la nomenclature A ELLE-MEME, telle que
        l'import l'a trouvee. L'ecart d'un lot auquel personne n'a touche est
        donc exactement zero, et rien n'est ni reecrit ni poste.

        CE QUI A CHANGE LE 09/12/2026. On recalculait TOUTES les barres au
        quotient des metres de la nomenclature, des que l'ecart avec les
        metres de LOGIKAL depassait un centimetre. Deux mesures qui ne
        tombent jamais exactement juste : l'arrondi des nomenclatures
        suffisait a franchir ce seuil, et le quotient ignorait le groupement
        des coupes du plan de coupe. Sur A26-03-01194/1, 12 barres sont
        devenues 10. Le besoin matiere part desormais du plan de coupe et ne
        bouge que de l'ecart de la nomenclature.
        cf. docs/pilotage/regle-barres-lot.md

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
            # LOGIKAL DIT 12, ODOO MET 12 : la base est relue dans le
            # fichier importe avant chaque generation.
            lot._rafraichir_base_logikal()
            lot._reprendre_nomenclatures_debit()
        return super().action_generate_orders()
