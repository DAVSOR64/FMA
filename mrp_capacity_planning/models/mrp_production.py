# -*- coding: utf-8 -*-
import logging
import math
from datetime import datetime, timedelta, time, date

import pytz
from odoo import models, fields, api, _
from odoo.exceptions import UserError, ValidationError

_logger = logging.getLogger(__name__)

#: Jours OUVRES entre la fin de fabrication et la livraison client. Le
#: retroplanning part de la livraison et recule d'autant pour poser la fin
#: de fab.
#:
#: LES DEUX NOMBRES ETAIENT PERMUTES (corrige le 11/12/2026) : la fin de fab
#: reculait de 6 jours et les composants n'arrivaient que 4 jours avant le
#: debut. On fabriquait donc trop tot pour livrer, et la matiere arrivait
#: trop tard pour commencer. Les deux valeurs vivent ici, nommees, pour
#: qu'un prochain reglage n'en deplace qu'une.
JOURS_SECURITE_LIVRAISON = 4

#: Jours OUVRES entre l'arrivee des composants et le DEBUT de fabrication.
#: Le transfert amont est date d'autant avant le premier jour de l'atelier,
#: sa date limite restant ce premier jour.
JOURS_AVANCE_COMPOSANTS = 6


class MrpProduction(models.Model):
    _inherit = "mrp.production"

    macro_forced_end = fields.Datetime(
        string="Fin macro forcée",
        copy=False,
        help="Date de fin de fabrication imposée (livraison - délai de sécurité)."
    )
    is_programmed = fields.Boolean(
        string="Programmé",
        compute="_compute_is_programmed",
        store=False,
    )

    @api.depends('workorder_ids.date_start', 'workorder_ids.date_finished', 'workorder_ids.state')
    def _compute_is_programmed(self):
        for production in self:
            active_wos = production.workorder_ids.filtered(lambda w: w.state not in ('done', 'cancel'))
            production.is_programmed = any(w.date_start or w.date_finished for w in active_wos)

    # ============================================================
    # « FIN DE FAB » : UNE SEULE DATE, DEUX CHAMPS
    # ============================================================
    # Le metier saisit « Fin de fab » sur l'OF : c'est ``macro_forced_end``,
    # le seul des deux champs qui soit affiche et modifiable. Le retroplanning
    # lisait pourtant ``x_studio_date_de_fin``, une date Studio retiree du
    # formulaire le 14/08/2026 — corriger « Fin de fab » restait donc sans
    # effet, le calcul repartait de l'ancienne date.
    #
    # Le champ Studio n'est pas supprime : ``export_powerbi`` et
    # ``fma_laquage_subcontracting`` le lisent, et la base porte l'historique.
    # Il devient un miroir, tenu par ``_set_date_fin_de_fab`` et par ``write``.
    # Plus jamais une seconde date saisissable qui contredit la premiere.

    def _date_fin_de_fab(self):
        """Jour de fin de fabrication de l'OF, ou ``False``.

        ``macro_forced_end`` fait foi. Le repli sur la date Studio couvre les
        OF planifies avant la bascule, dont seul ce champ etait renseigne.

        Seul le **jour** compte : le retroplanning raisonne en jours ouvres et
        repose l'heure lui-meme, celle de fermeture du dernier poste. On lit
        donc la date brute, sans conversion de fuseau — exactement ce que
        faisait ``end_fab_dt.date()`` jusqu'ici.
        """
        self.ensure_one()
        fin = self.macro_forced_end or getattr(self, 'x_studio_date_de_fin', False)
        return fields.Date.to_date(fin) if fin else False

    def _set_date_fin_de_fab(self, valeur, workcenter=None):
        """Pose la fin de fab sur les deux champs d'un seul geste.

        ``valeur`` accepte un jour ou un datetime. Un jour est ramene au soir
        du dernier poste replanifiable : « Fin de fab » designe la fin d'une
        journee de travail, pas son debut.

        ``x_studio_date_de_fin`` n'existe que si le module ``custom`` est
        charge — il n'est pas une dependance d'ici.
        """
        self.ensure_one()
        if not valeur:
            return False
        jour = fields.Date.to_date(valeur)
        if isinstance(valeur, datetime):
            fin_dt = valeur
        else:
            poste = workcenter or self._dernier_poste_planifie()
            fin_dt = self._evening_dt(jour, poste) if poste \
                else datetime.combine(jour, time(17, 0))
        vals = {'macro_forced_end': fin_dt}
        if 'x_studio_date_de_fin' in self._fields:
            vals['x_studio_date_de_fin'] = jour
        self.with_context(mail_notrack=True).write(vals)
        return jour

    def _dernier_poste_planifie(self):
        """Poste de la derniere operation replanifiable, pour l'heure de fin."""
        self.ensure_one()
        workorders = self._get_replannable_workorders_from_date_fin()
        return workorders[-1].workcenter_id if workorders else False


    def action_open_add_component_need_wizard(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Ajouter un besoin"),
            "res_model": "mrp.add.component.need.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {
                "active_model": "mrp.production",
                "active_id": self.id,
                "default_production_id": self.id,
            },
        }

    def _is_really_programmed(self):
        self.ensure_one()
        active_wos = self.workorder_ids.filtered(lambda w: w.state not in ('done', 'cancel'))
        return any(w.date_start or w.date_finished for w in active_wos)
    


    def _planning_operation_rank(self, wo):
        """Retourne un rang métier stable pour l'ordre des opérations FMA."""
        self.ensure_one()
        label = " ".join(filter(None, [
            getattr(wo, 'name', '') or '',
            getattr(getattr(wo, 'operation_id', False), 'name', '') or '',
            getattr(getattr(wo, 'workcenter_id', False), 'name', '') or '',
        ])).lower()

        mapping = [
            ('débit', 10), ('debit', 10),
            ('cu', 20), ('banc', 20),
            ('usinage', 30),
            ('montage', 40),
            ('vitrage', 50),
            ('emballage', 60),
        ]
        for token, rank in mapping:
            if token in label:
                return rank
        return 999

    def _is_workorder_started(self, wo):
        """Retourne True si l'OT a réellement démarré et ne doit plus être replanifié.

        Attention : dans ce module, date_start peut être une simple date planifiée.
        On ne s'appuie donc pas dessus seule pour décider qu'une opération est commencée.
        """
        self.ensure_one()
        return bool(
            wo
            and (
                wo.state in ('progress', 'done')
                or bool(getattr(wo, 'duration', False))
                or bool(getattr(wo, 'qty_produced', False))
                or bool(getattr(wo, 'date_finished', False) and wo.state == 'done')
            )
        )

    def _ordered_workorders_for_planning(self, include_progress=True):
        """Renvoie les OT éligibles au planning dans l'ordre métier, sans rien écrire."""
        self.ensure_one()
        workorders = self.workorder_ids.filtered(lambda w: w.state not in ('done', 'cancel'))
        if not include_progress:
            workorders = workorders.filtered(lambda w: not self._is_workorder_started(w))
        self._resequence_workorders_from_workcenter_code()
        return workorders.sorted(lambda w: (w.op_sequence or 9999, w.id))

    def _get_replannable_workorders_from_date_fin(self):
        """OT à replanifier quand l'OF a déjà démarré.

        Règle métier :
        - on ne touche jamais aux OT déjà démarrés / terminés ;
        - on replanifie uniquement les OT non commencés ;
        - si un OT a commencé au milieu de la gamme, seuls les suivants non commencés sont recalculés.
        """
        self.ensure_one()
        self._resequence_workorders_from_workcenter_code()
        active_wos = self.workorder_ids.filtered(lambda w: w.state not in ('done', 'cancel'))             .sorted(lambda w: (w.op_sequence or 9999, w.id))
        if not active_wos:
            return active_wos

        replannable = active_wos.filtered(lambda w: not self._is_workorder_started(w))
        return replannable.sorted(lambda w: (w.op_sequence or 9999, w.id))

    def _resequence_workorders_from_workcenter_code(self):
        """Recalcule op_sequence ET sequence depuis le code du poste.

        POURQUOI `sequence` AUSSI, ET PAS SEULEMENT `op_sequence`.
        `op_sequence` est a nous : le retroplanning s'en sert pour ordonner
        les operations, et il avait raison. Mais ODOO, lui, ne le connait
        pas : il lit le champ natif `sequence`, reste dans l'ordre de
        CREATION de la gamme. Et quand on ecrit la date d'un ordre de
        travail, mrp_workorder.write fait ceci (addons/mrp, v19) :

            if workorder == workorder.production_id.workorder_ids[0] \
                    and 'date_start' in values:
                workorder.production_id.write({'date_start': ...})
            if workorder == workorder.production_id.workorder_ids[-1] \
                    and 'date_finished' in values:
                workorder.production_id.write({'date_finished': ...})

        Son « premier » et son « dernier » se lisent donc sur `sequence`.
        Mesure sur LRE/LRE/05247 : gamme creee Montage, CU, Usinage — donc
        sequence 100, 101, 102 — alors que l'ordre reel est CU (20), Usinage
        (30), Montage (40). Le cycle avait bien pose le 9 mars sur l'OF ;
        l'ecriture du Montage, « premier » au sens d'Odoo, l'a ecrase par le
        11 mars. Son jumeau 05246, dont la gamme etait creee dans le bon
        ordre, tombait juste par chance.

        Aligner les deux champs fait que le premier d'Odoo est le vrai
        premier. Cela corrige du meme geste l'ORDRE AFFICHE a l'atelier, qui
        listait le montage avant l'usinage.
        """
        self.ensure_one()
        for wo in self.workorder_ids.filtered(lambda w: w.state not in ('done', 'cancel')):
            code = wo.workcenter_id.code if wo.workcenter_id else False
            try:
                seq = int(str(code).strip())
            except (TypeError, ValueError, AttributeError):
                seq = 9999
            vals = {}
            if wo.op_sequence != seq:
                vals['op_sequence'] = seq
            if 'sequence' in wo._fields and wo.sequence != seq:
                vals['sequence'] = seq
            if vals:
                wo.write(vals)
        return True

    def _resequence_workorders_for_planning(self, workorders):
        """Sécurise le flux de planning et remet op_sequence depuis le code poste."""
        self.ensure_one()
        if not workorders:
            return workorders
        self._resequence_workorders_from_workcenter_code()
        return workorders.sorted(lambda w: (w.op_sequence or 9999, w.id))

    def _log_wo_dates(self, label, workorders):
        _logger.info("=== %s | MO %s | WO count=%s ===", label, self.name, len(workorders))
        for wo in workorders:
            _logger.info(
                "WO %s | state=%s | wc=%s | macro=%s | date_start=%s | date_finished=%s | duration=%s",
                wo.name,
                wo.state,
                wo.workcenter_id.display_name if wo.workcenter_id else None,
                getattr(wo, "macro_planned_start", None),
                wo.date_start,
                wo.date_finished,
                wo.duration_expected,
            )


    def _debug_log_wo_db_state(self, wo, label):
        """Trace ORM + SQL de l'etat des dates d'un OT.

        C'est de l'instrumentation de mise au point, et rien d'autre. Chaque
        appel invalide le cache de l'enregistrement, le relit, interroge le
        CATALOGUE PostgreSQL puis la table : une demi-douzaine de requetes.
        Elle etait appelee deux fois par ecriture d'OT, donc une quinzaine de
        fois par ordre de fabrication — payees a chaque confirmation de devis
        et a chaque « Generer les OF ». L'invalidation du cache n'etait pas
        gratuite non plus : elle forcait une relecture de l'OT derriere.

        Elle ne s'execute donc plus qu'en DEBUG. Pour la retrouver, monter le
        niveau du module dans les parametres techniques :

            odoo.addons.mrp_capacity_planning: DEBUG
        """
        if not _logger.isEnabledFor(logging.DEBUG):
            return
        self.ensure_one()
        field_names = [f for f in ("macro_planned_start", "date_start", "date_finished") if f in wo._fields]
        try:
            wo.flush_recordset(field_names)
        except Exception:
            pass
        try:
            wo.invalidate_recordset(field_names)
        except Exception:
            pass

        _logger.debug(
            "TRACE %s | ORM | WO %s (id=%s) | macro=%s | date_start=%s | date_finished=%s",
            label, wo.name, wo.id,
            getattr(wo, "macro_planned_start", False),
            getattr(wo, "date_start", False),
            getattr(wo, "date_finished", False),
        )

        try:
            self.env.cr.execute(
                """
                SELECT column_name
                  FROM information_schema.columns
                 WHERE table_name = 'mrp_workorder'
                   AND column_name IN ('macro_planned_start', 'date_start', 'date_finished')
                ORDER BY column_name
                """
            )
            cols = [r[0] for r in self.env.cr.fetchall()]
            if cols:
                query = "SELECT %s FROM mrp_workorder WHERE id = %%s" % ", ".join(cols)
                self.env.cr.execute(query, (wo.id,))
                row = self.env.cr.fetchone()
                _logger.debug("TRACE %s | SQL | WO %s (id=%s) | %s", label, wo.name, wo.id, dict(zip(cols, row or [])))
        except Exception as e:
            _logger.debug("TRACE %s | SQL | WO %s (id=%s) | erreur lecture SQL: %s", label, wo.name, wo.id, e)

    def _force_write_wo_dates_sql(self, wo, macro_dt=False, start_dt=False, end_dt=False, nb_resources=False):
        """Fallback SQL si l'ORM n'a pas persisté les dates OT."""
        sets = []
        params = []

        # Une seule lecture du catalogue pour les quatre colonnes : la
        # version precedente l'interrogeait une fois PAR colonne.
        self.env.cr.execute(
            """
            SELECT column_name
              FROM information_schema.columns
             WHERE table_name = 'mrp_workorder'
               AND column_name = ANY(%s)
            """,
            (['macro_planned_start', 'date_start', 'date_finished',
              'x_nb_resources'],)
        )
        colonnes = {r[0] for r in self.env.cr.fetchall()}

        def _add(col, val):
            if col in colonnes:
                sets.append(f"{col} = %s")
                params.append(val)

        _add('macro_planned_start', fields.Datetime.to_string(macro_dt) if macro_dt else False)
        _add('date_start', fields.Datetime.to_string(start_dt) if start_dt else False)
        _add('date_finished', fields.Datetime.to_string(end_dt) if end_dt else False)
        if nb_resources is not False:
            _add('x_nb_resources', nb_resources)

        if not sets:
            _logger.info("TRACE FORCE SQL | WO %s (id=%s) | aucune colonne trouvée", wo.name, wo.id)
            return

        params.append(wo.id)
        sql = "UPDATE mrp_workorder SET %s WHERE id = %%s" % ", ".join(sets)
        self.env.cr.execute(sql, params)
        _logger.warning(
            "TRACE FORCE SQL | WO %s (id=%s) | SQL fallback exécuté | macro=%s | start=%s | end=%s | nb=%s",
            wo.name, wo.id, macro_dt, start_dt, end_dt, nb_resources
        )

    def _write_wo_schedule_debug(self, wo, macro_dt, start_dt, end_dt, nb_resources=1):
        """Écrit les dates OT et pose des traces fortes. Fallback SQL si l'ORM n'écrit rien."""
        self.ensure_one()
        self._debug_log_wo_db_state(wo, 'BEFORE WRITE')

        vals = {}
        if 'macro_planned_start' in wo._fields:
            vals['macro_planned_start'] = macro_dt
        if 'date_start' in wo._fields:
            vals['date_start'] = start_dt
        if 'date_finished' in wo._fields:
            vals['date_finished'] = end_dt
        if 'x_nb_resources' in wo._fields:
            vals['x_nb_resources'] = nb_resources

        _logger.info("TRACE WRITE PREPARE | WO %s (id=%s) | vals=%s", wo.name, wo.id, vals)

        if vals:
            # bypass_duration_calculation : SANS LUI, LA FIN ECRITE EST JETEE.
            #
            # mrp.workorder.write() d'Odoo 19 contient ceci :
            #
            #     if 'duration_expected' not in values and not self.env.context.get(
            #             'bypass_duration_calculation'):
            #         if values.get('date_start') and values.get('date_finished'):
            #             values['date_finished'] = workorder._calculate_date_finished(...)
            #
            # Ecrire le debut ET la fin dans le meme write fait donc remplacer
            # notre fin par celle de plan_hours : la duree etalee sur le
            # calendrier d'UNE ressource du poste, en sautant au passage les
            # creneaux deja reserves par les autres ordres. Le cycle CH13
            # posait 5 jours ouvres de montage pour A26-12-10714 ; la base en
            # recevait 12, et la fenetre dependait du carnet des voisins.
            #
            # L'autre branche du meme bloc recalcule duration_expected depuis
            # les dates : sans ce contexte, poser une fenetre de 5 jours
            # ramenerait les 88 h du pricer aux 39 h que le calendrier ouvre.
            # Le drapeau protege donc les DEUX grandeurs — la fenetre vient du
            # cycle, la duree vient du pricer, et aucune ne recalcule l'autre.
            wo.with_context(
                mail_notrack=True,
                skip_macro_recalc=True,
                skip_shift_chain=True,
                allow_wo_clear=True,
                bypass_duration_calculation=True,
            ).write(vals)

        self._debug_log_wo_db_state(wo, 'AFTER ORM WRITE')

        # fallback dur si l'ORM n'a rien laissé en base
        wo.invalidate_recordset([f for f in ('macro_planned_start', 'date_start', 'date_finished') if f in wo._fields])
        if (
            ('macro_planned_start' in wo._fields and not wo.macro_planned_start)
            or ('date_start' in wo._fields and not wo.date_start)
            or ('date_finished' in wo._fields and not wo.date_finished)
        ):
            # PAS de commit ici. Il validait la transaction en cours de
            # confirmation de devis : si la suite echouait, la planification
            # etait ecrite et la commande non. L'UPDATE fait partie de la
            # transaction et sera valide avec elle.
            self._force_write_wo_dates_sql(wo, macro_dt, start_dt, end_dt, nb_resources)
            self._debug_log_wo_db_state(wo, 'AFTER SQL FALLBACK')

    def _restore_wo_schedule_after_mo_update(self, wo_payloads):
        """Réapplique les dates OT après écriture sur l'OF, car Odoo peut les vider."""
        self.ensure_one()
        for payload in wo_payloads:
            wo = payload.get('wo')
            if not wo or not wo.exists():
                continue
            self._write_wo_schedule_debug(
                wo,
                payload.get('macro_dt'),
                payload.get('start_dt'),
                payload.get('end_dt'),
                payload.get('nb_resources', 1),
            )
        self.env.cr.flush()

    # ============================================================
    # ENTRY POINT FROM SALE ORDER (SO -> MO)
    # ============================================================
    def _macro_payloads_depuis_livraison(
            self, sale_order, security_days=JOURS_SECURITE_LIVRAISON):
        """Retroplanning de CET OF, calcule SANS RIEN ECRIRE.

        Renvoie ``(end_fab_dt, payloads)`` : la fin de fabrication visee,
        et pour chaque ordre de travail les dates a lui poser.

        Separer le calcul de l'ecriture est ce qui permet de planifier
        plusieurs OF puis de GROUPER leurs ecritures — voir
        ``compute_macro_schedule_from_sale_batch``.
        """
        self.ensure_one()
        # Meme inversion qu'en _get_macro_target_date : l'engagement d'abord.
        raw_delivery = sale_order.commitment_date \
            or getattr(sale_order, "so_date_de_livraison_prevu", False) \
            or getattr(sale_order, "x_studio_date_de_livraison_prevu", False)

        delivery_dt = fields.Datetime.to_datetime(raw_delivery)
        if not delivery_dt:
            _logger.info("SO %s : pas de date prévue de livraison -> pas de macro planning", sale_order.name)
            return False, []


        # _ordered_workorders_for_planning repose deja op_sequence depuis le
        # code du poste et trie dessus. Les deux appels qui suivaient
        # refaisaient le meme travail sur le meme jeu d'OT : trois
        # resequencages la ou un seul dit la meme chose.
        workorders = self._ordered_workorders_for_planning(include_progress=True)
        if not workorders:
            _logger.info("MO %s : aucun WO", self.name)
            return False, []

        # Fin fabrication = livraison - délai sécurité en jours ouvrés (calendrier société)
        end_fab_dt = self._add_working_days_company(delivery_dt, -float(security_days))
        end_fab_day = end_fab_dt.date()


        _logger.info("MO %s : delivery=%s security_days=%s end_fab_day=%s",
                     self.name, delivery_dt, security_days, end_fab_day)

        # Planif backward en jours ouvrés => on remplit UNIQUEMENT macro_planned_start
        last_wc = workorders[-1].workcenter_id
        current_end_day = self._previous_or_same_working_day(end_fab_day, last_wc)

        payloads = []
        # Backward : dernière -> première
        for wo in workorders.sorted(lambda w: (w.op_sequence or 9999, w.id), reverse=True):
            wc = wo.workcenter_id
            cal = wc.resource_calendar_id or self.env.company.resource_calendar_id
            hours_per_day = cal.hours_per_day or 7.8

            duration_minutes = wo.duration_expected or 0.0
            duration_hours, nb_resources = self._get_effective_duration_hours(wo)
            required_days = max(1, int(math.ceil(duration_hours / hours_per_day)))

            # Bloc de required_days se terminant à current_end_day
            last_day = self._previous_or_same_working_day(current_end_day, wc)
            first_day = last_day
            # « _jour » et non « _ » : boucler sur « _ » en fait une variable locale
            # de la methode et casse les messages _(...) (UnboundLocalError).
            for _jour in range(required_days - 1):
                first_day = self._previous_working_day(first_day, wc)

            # macro_planned_start = début du bloc (matin)
            macro_dt = self._morning_dt(first_day, wc)
            end_dt = self._evening_dt(last_day, wc)

            payloads.append({
                'wo': wo,
                'macro_dt': macro_dt,
                'start_dt': macro_dt,
                'end_dt': end_dt,
                'nb_resources': nb_resources,
            })

            _logger.info(
                "WO %s (%s): %s -> %s | brut=%.0f min | eff=%.2fh => %d j | %d ressource(s) | macro=%s",
                wo.name, wc.display_name, first_day, last_day,
                wo.duration_expected or 0, duration_hours, required_days, nb_resources, macro_dt
            )

            # Décalage "veille ouvrée" entre opérations
            current_end_day = self._previous_working_day(first_day, wc)

        return end_fab_dt, payloads

    def _vals_dates_of(self, start_dt, end_dt):
        """Les champs de date de l'OF, selon ceux que porte la version."""
        vals = {}
        # Eviter de reecrire trop de champs : Odoo peut vider les dates OT.
        if "date_finished" in self._fields:
            vals["date_finished"] = end_dt
        if "date_planned_finished" in self._fields:
            vals["date_planned_finished"] = end_dt
        if "date_deadline" in self._fields:
            vals["date_deadline"] = end_dt
        if "date_start" in self._fields:
            vals["date_start"] = start_dt
        if "date_planned_start" in self._fields:
            vals["date_planned_start"] = start_dt
        return vals

    def _dates_of_figees(self):
        """Vrai si des OT sont commences : on ne touche plus aux dates de l'OF.

        Sinon Odoo tente une deplanification standard et bloque avec
        « Certains ordres de travail sont deja termines... ».
        """
        self.ensure_one()
        return any(
            self._is_workorder_started(wo)
            for wo in self.workorder_ids.filtered(lambda w: w.state != "cancel")
        )

    def compute_macro_schedule_from_sale(
            self, sale_order, security_days=JOURS_SECURITE_LIVRAISON):
        """Planifie UN ordre de fabrication depuis la date de livraison."""
        self.ensure_one()
        end_fab_dt, payloads = self._macro_payloads_depuis_livraison(
            sale_order, security_days)
        if not payloads:
            return False

        # Une seule ecriture pour les deux champs de fin de fab : ils ne
        # peuvent plus diverger, et l'heure calculee est conservee telle
        # quelle.
        self._set_date_fin_de_fab(end_fab_dt)

        # L'OF D'ABORD, LES OT ENSUITE.
        #
        # Ecrire date_start sur l'ordre de fabrication fait replanifier ses
        # ordres de travail par Odoo, donc VIDER les dates qu'on venait d'y
        # poser — c'est la trace « date_start=False » dans les logs. Il
        # fallait ensuite les reecrire toutes
        # (_restore_wo_schedule_after_mo_update) : une passe d'ecriture
        # entiere par ordre de fabrication, uniquement pour reparer le degat
        # de l'etape precedente. Mesure sur un OF a quatre operations : 0,85 s
        # de premiere passe, 2,51 s d'ecriture de l'OF, 1,20 s de
        # restauration.
        #
        # En datant l'OF AVANT ses OT, plus rien ne vient les effacer
        # derriere, et la passe de restauration disparait. Le debut est
        # connu sans relire les OT : il vient d'etre calcule.
        #
        # La lecture SQL des dates qui precedait n'a plus d'objet non plus :
        # elle servait a recuperer ce qu'on venait d'ecrire, pour le reecrire.
        debuts = [p['macro_dt'] for p in payloads if p['macro_dt']]
        self._update_mo_dates_from_macro(
            forced_end_dt=end_fab_dt,
            start_dt=min(debuts) if debuts else None,
        )

        for payload in payloads:
            self._write_wo_schedule_debug(
                payload['wo'],
                payload['macro_dt'],
                payload['start_dt'],
                payload['end_dt'],
                payload['nb_resources'],
            )
        self.env.cr.flush()

        _logger.info(
            "MO %s : planifie | OF %s -> %s | %s OT ecrits UNE SEULE fois",
            self.name, self.date_start, self.date_finished, len(payloads),
        )

        # ✅ Recaler les pickings composants depuis le début fab (MO.date_start)
        self._update_components_picking_dates()

        return True

    def compute_macro_schedule_from_sale_batch(self, sale_order=None,
                                               security_days=JOURS_SECURITE_LIVRAISON):
        """Planifie PLUSIEURS ordres de fabrication en groupant les ecritures.

        Chaque OF garde ses propres dates : rien n'est mutualise du calcul,
        qui reste fait ordre par ordre, ni du resultat. Ce qui est groupe,
        c'est l'ECRITURE — et seulement entre OF qui aboutissent exactement
        aux memes dates.

        C'est le cas courant : les N menuiseries d'un lot partagent la
        commande, donc la date de livraison, donc le meme retroplanning. Un
        ``write`` sur les seize OF pose les memes dates sur chacun des seize,
        et chacun les porte ensuite individuellement. Deux OF qui aboutissent
        a des dates differentes tombent dans deux groupes differents et sont
        ecrits separement.

        Ce que ca evite : ecrire ``date_start`` sur un OF fait redater par
        Odoo tous ses mouvements de stock et leurs echeances, ce qui se
        propage aux transferts puis aux lignes d'achat. Mesure sur la
        staging : 2,51 s, par ordre de fabrication. Pour un lot de seize
        menuiseries, c'est quarante secondes passees a refaire seize fois une
        cascade identique.

        ``sale_order`` peut etre omis : chaque OF remonte alors a sa propre
        commande, comme le fait la version unitaire.
        """
        groupes = {}
        for mo in self:
            commande = sale_order
            if commande is None:
                cible, commande = mo._get_macro_target_date()
                if not cible:
                    continue
            end_fab_dt, payloads = mo._macro_payloads_depuis_livraison(
                commande or mo, security_days)
            if not payloads:
                continue
            mo._set_date_fin_de_fab(end_fab_dt)
            debuts = [p['macro_dt'] for p in payloads if p['macro_dt']]
            cle = (min(debuts) if debuts else None, end_fab_dt)
            groupes.setdefault(cle, []).append((mo, payloads))

        for (start_dt, end_fab_dt), couples in groupes.items():
            # Les OF dont des OT sont commences gardent leurs dates : leurs
            # OT non commences, eux, sont bien recalcules.
            a_dater = self.browse([
                mo.id for mo, _payloads in couples if not mo._dates_of_figees()
            ])
            if a_dater and start_dt:
                a_dater.with_context(
                    mail_notrack=True,
                    from_macro_update=True,
                    skip_macro_recalc=True,
                ).write(a_dater[:1]._vals_dates_of(start_dt, end_fab_dt))

            # Les OT ensuite, comme dans la version unitaire : l'ecriture de
            # l'OF ne peut plus effacer leurs dates puisqu'elle precede.
            for mo, payloads in couples:
                for payload in payloads:
                    mo._write_wo_schedule_debug(
                        payload['wo'],
                        payload['macro_dt'],
                        payload['start_dt'],
                        payload['end_dt'],
                        payload['nb_resources'],
                    )
            self.env.cr.flush()

            for mo, _payloads in couples:
                mo._update_components_picking_dates()

        _logger.info(
            "Planification groupee : %s OF, %s ecriture(s) d'OF",
            len(self), len(groupes),
        )
        return True


    # ============================================================
    # ENTRY POINT FROM REPLANIFIER (date_fin custom -> backward)
    # ============================================================
    def compute_macro_schedule_from_date_fin(self):
        """
        Appelé par le bouton Replanifier (via action_apply_replan_preview).
        - Source : « Fin de fab » (macro_forced_end, saisi par l'utilisateur)
        - Bloque si cette date > so_date_de_livraison_prevu
        - Calcule backward depuis cette date
        - Écrit macro_planned_start + date_start + date_finished sur chaque WO
        - Met à jour dates OF + transfert composants
        """
        self.ensure_one()
        from odoo.exceptions import UserError, ValidationError

        # 1) Récupérer « Fin de fab » : macro_forced_end, repli date Studio
        x_end = self._date_fin_de_fab()
        if not x_end:
            raise UserError(_("La date « Fin de fab » n'est pas renseignée sur l'OF."))

        workorders = self._get_replannable_workorders_from_date_fin()
        if not workorders:
            raise UserError(_("Aucune opération non commencée à replanifier sur cet OF."))

        # 2) Récupérer la date de livraison client
        delivery_dt, sale_order = self._get_macro_target_date()

        # 3) Blocage si date de fin fab > date de livraison
        if delivery_dt:
            delivery_date = delivery_dt.date() if hasattr(delivery_dt, 'date') else delivery_dt
            if x_end > delivery_date:
                days_late = (x_end - delivery_date).days
                raise ValidationError(_(
                    "⚠️ BLOCAGE : La date de fin de fabrication dépasse la date de livraison client !\n\n"
                    "Date de fin fab :    %s\n"
                    "Date de livraison :  %s\n"
                    "Retard :             %d jours\n\n"
                    "Modifiez la date de fin ou négociez la date de livraison avant de replanifier."
                ) % (
                    x_end.strftime('%d/%m/%Y'),
                    delivery_date.strftime('%d/%m/%Y'),
                    days_late,
                ))

        # 4) Convertir x_end en datetime fin de journée
        last_wc_sorted = workorders[-1].workcenter_id
        end_fab_dt = self._evening_dt(x_end, last_wc_sorted) if last_wc_sorted \
            else datetime.combine(x_end, time(17, 0))

        _logger.info("MO %s : REPLANIFIER depuis Fin de fab=%s → end_fab_dt=%s",
                     self.name, x_end, end_fab_dt)

        payloads = []
        # 5) Backward : dernière opération → première
        end_fab_day = x_end
        last_wc = workorders[-1].workcenter_id
        current_end_day = self._previous_or_same_working_day(end_fab_day, last_wc)

        for wo in workorders.sorted(
            lambda w: (w.op_sequence or 9999, w.id), reverse=True
        ):
            wc = wo.workcenter_id
            cal = wc.resource_calendar_id or self.env.company.resource_calendar_id
            hours_per_day = cal.hours_per_day or 7.8

            duration_hours, nb_resources = self._get_effective_duration_hours(wo)
            required_days = max(1, int(math.ceil(duration_hours / hours_per_day)))

            last_day = self._previous_or_same_working_day(current_end_day, wc)
            first_day = last_day
            for _jour in range(required_days - 1):
                first_day = self._previous_working_day(first_day, wc)

            macro_dt = self._morning_dt(first_day, wc)
            end_dt = self._evening_dt(last_day, wc)

            payloads.append({
                'wo': wo,
                'macro_dt': macro_dt,
                'start_dt': macro_dt,
                'end_dt': end_dt,
                'nb_resources': nb_resources,
            })

            _logger.info(
                "WO %s (%s): %s -> %s | eff=%.2fh | %d j | macro=%s",
                wo.name, wc.display_name, first_day, last_day,
                duration_hours, required_days, macro_dt
            )

            current_end_day = self._previous_working_day(first_day, wc)

        # Meme inversion que pour la confirmation du devis : l'OF d'abord,
        # ses OT ensuite. Son ecriture ne peut plus effacer les leurs, donc
        # la passe de restauration n'a plus de raison d'etre — ni les deux
        # relectures SQL de controle qui l'encadraient, deux requetes par
        # ordre de travail dont le seul role etait de verifier que la
        # reecriture avait bien eu lieu.
        debuts = [p['macro_dt'] for p in payloads if p['macro_dt']]
        self._update_mo_dates_from_macro(
            forced_end_dt=end_fab_dt,
            start_dt=min(debuts) if debuts else None,
        )

        for payload in payloads:
            self._write_wo_schedule_debug(
                payload['wo'],
                payload['macro_dt'],
                payload['start_dt'],
                payload['end_dt'],
                payload['nb_resources'],
            )
        self.env.cr.flush()

        self._update_components_picking_dates()

        _logger.info("MO %s : REPLANIFIER terminé", self.name)
        return True


    def button_plan(self):
        _logger.warning("********** BUTTON_PLAN FORCE REAL DATES **********")

        for production in self:
            _logger.warning(
                "BUTTON_PLAN | OF=%s | nb_workorders=%s",
                production.name,
                len(production.workorder_ids),
            )

            sorted_wos = production.workorder_ids.sorted(
                key=lambda w: (w.macro_planned_start or fields.Datetime.now())
            )

            for wo in sorted_wos:
                macro_start = wo.macro_planned_start
                if not macro_start:
                    _logger.warning("BUTTON_PLAN | WO=%s | SKIP no macro", wo.name)
                    continue

                start_dt = macro_start.replace(hour=7, minute=30, second=0, microsecond=0)

                duration_hours, nb_resources = production._get_effective_duration_hours(wo)
                if duration_hours <= 0:
                    duration_hours = 0.01

                end_dt = start_dt + timedelta(hours=duration_hours)

                _logger.warning(
                    "BUTTON_PLAN | WO=%s | macro=%s | start=%s | end=%s | duration=%s | nb_res=%s",
                    wo.name, macro_start, start_dt, end_dt, duration_hours, nb_resources
                )

                # 1) write ORM
                wo.sudo().write({
                    'date_start': start_dt,
                    'date_finished': end_dt,
                })

                # 2) flush + invalidate cache
                wo.flush_recordset()
                wo.invalidate_recordset(['date_start', 'date_finished'])

                # 3) contrôle DB direct
                self.env.cr.execute("""
                    SELECT date_start, date_finished
                    FROM mrp_workorder
                    WHERE id = %s
                """, (wo.id,))
                row = self.env.cr.fetchone()

                _logger.warning(
                    "BUTTON_PLAN | WO=%s | AFTER ORM DB=%s",
                    wo.name, row
                )

                # 4) fallback SQL si l'ORM n'a rien écrit
                if not row or not row[0] or not row[1]:
                    self.env.cr.execute("""
                        UPDATE mrp_workorder
                        SET date_start = %s,
                            date_finished = %s,
                            write_date = NOW(),
                            write_uid = %s
                        WHERE id = %s
                    """, (start_dt, end_dt, self.env.user.id, wo.id))

                    self.env.cr.execute("""
                        SELECT date_start, date_finished
                        FROM mrp_workorder
                        WHERE id = %s
                    """, (wo.id,))
                    row2 = self.env.cr.fetchone()

                    _logger.warning(
                        "BUTTON_PLAN | WO=%s | AFTER SQL DB=%s",
                        wo.name, row2
                    )

            # recalcul du booléen si tu l'utilises pour masquer le bouton
            if 'is_programmed' in production._fields:
                production._compute_is_programmed()

        _logger.warning("********** BUTTON_PLAN FORCE REAL DATES END **********")
        return True
    
    def button_unplan(self):
        """Déprogrammation standard sans effacer les dates macro."""
        return super(MrpProduction, self.with_context(allow_wo_clear=True)).button_unplan()

    def apply_macro_to_workorders_dates(self):
        """
        Écrit date_start/date_finished des WO à partir de macro_planned_start + durée (jours ouvrés)
        pour toutes les WO non done/cancel.
        """
        self.ensure_one()

        workorders = self._resequence_workorders_for_planning(self._ordered_workorders_for_planning(include_progress=True))
        if not workorders:
            return

        # Tri ordre de fabrication
        self._resequence_workorders_from_workcenter_code()
        workorders = self.workorder_ids.filtered(lambda w: w.id in workorders.ids).sorted(lambda w: (w.op_sequence or 9999, w.id))

        for wo in workorders:
            if not wo.macro_planned_start:
                continue

            wc = wo.workcenter_id
            cal = wc.resource_calendar_id or self.env.company.resource_calendar_id
            hours_per_day = cal.hours_per_day or 7.8

            duration_hours, _nb = self._get_effective_duration_hours(wo)
            required_days = max(1, int(math.ceil(duration_hours / hours_per_day)))

            start_day = fields.Datetime.to_datetime(wo.macro_planned_start).date()
            last_day = start_day
            for _jour in range(required_days - 1):
                last_day = self._next_working_day(last_day, wc)

            start_dt = self._morning_dt(start_day, wc)
            end_dt = self._evening_dt(last_day, wc)

            self._set_wo_planning_dates(wo, start_dt, end_dt)

    def _set_wo_planning_dates(self, wo, start_dt, end_dt):
        vals = {}
        # Champs planifiés (selon version)
        if "date_planned_start" in wo._fields:
            vals["date_planned_start"] = start_dt
        if "date_planned_finished" in wo._fields:
            vals["date_planned_finished"] = end_dt
    
        # Fallback (certaines versions)
        if not vals:
            if "date_start" in wo._fields:
                vals["date_start"] = start_dt
            if "date_finished" in wo._fields:
                vals["date_finished"] = end_dt
    
        if vals:
            # skip_shift_chain : évite que le write WO déclenche _shift_workorders_after
            # skip_macro_recalc : évite un recalcul macro en boucle
            # bypass_duration_calculation : la fenetre posee ici est voulue,
            # et Odoo la remplacerait par plan_hours
            # (cf. _write_wo_schedule_debug).
            wo.with_context(mail_notrack=True, skip_shift_chain=True,
                            skip_macro_recalc=True,
                            bypass_duration_calculation=True).write(vals)


    # ============================================================
    # MO DATES UPDATE (FROM MACRO)
    # ============================================================
    def _update_mo_dates_from_macro(self, forced_end_dt=None, start_dt=None):
        """
        Recale l'OF sur :
        - début = ``start_dt`` si fourni, sinon min(WO.macro_planned_start)
        - fin = forced_end_dt si fourni, sinon fin calculée depuis les WO

        ``start_dt`` permet d'appeler cette méthode AVANT d'avoir écrit les
        dates des OT : l'appelant vient de les calculer, il connaît le début
        sans avoir besoin de les relire. C'est ce qui permet de dater l'OF
        d'abord et ses OT ensuite, et d'économiser une passe d'écriture
        entière par ordre de fabrication.
        """
        self.ensure_one()

        wos = self.workorder_ids.filtered(
            lambda w: w.state not in ("done", "cancel") and w.macro_planned_start
        )
        if start_dt is None:
            if not wos:
                return
            start_dt = min(wos.mapped("macro_planned_start"))
    
        # 1) Fin forcée = livraison - délai sécurité (jours ouvrés société)
        if forced_end_dt:
            end_dt = fields.Datetime.to_datetime(forced_end_dt)
            _logger.info("OF %s : forced_end_dt=%s", self.name, end_dt)
        else:
            # 2) Sinon : fin = max fin WO calculée
            end_candidates = []
            for wo in wos:
                wc = wo.workcenter_id
                cal = wc.resource_calendar_id or self.env.company.resource_calendar_id
                hours_per_day = cal.hours_per_day or 7.8
    
                duration_hours, _nb = self._get_effective_duration_hours(wo)
                required_days = max(1, int(math.ceil(duration_hours / hours_per_day)))
    
                start_day = fields.Datetime.to_datetime(wo.macro_planned_start).date()
                last_day = start_day
                for _jour in range(required_days - 1):
                    last_day = self._next_working_day(last_day, wc)
    
                end_candidates.append(self._evening_dt(last_day, wc))
    
            end_dt = max(end_candidates) if end_candidates else start_dt
    
        if self._dates_of_figees():
            _logger.info(
                "OF %s : dates natives OF non mises à jour car des OT sont déjà "
                "commencés/terminés. Les OT non commencés restent recalculés.",
                self.name,
            )
            return

        vals = self._vals_dates_of(start_dt, end_dt)

        if vals:
            self.with_context(
                mail_notrack=True,
                from_macro_update=True,
                skip_macro_recalc=True,
            ).write(vals)


    # ============================================================
    # MO DATES UPDATE (FROM WO DATES)
    # ============================================================
    def _update_mo_dates_from_workorders_dates_only(self):
        """
        Après button_plan (où on écrit date_start/date_finished des WO),
        on recale les dates de l'OF sur les WO.
        """
        self.ensure_one()

        wos = self.workorder_ids.filtered(
            lambda w: w.state not in ("done", "cancel") and w.date_start and w.date_finished
        )
        if not wos:
            return

        first_wo = wos.sorted("date_start")[0]
        last_wo = wos.sorted("date_finished")[-1]

        vals = {}
        if "date_start" in self._fields:
            vals["date_start"] = first_wo.date_start
        if "date_finished" in self._fields:
            vals["date_finished"] = last_wo.date_finished
        if "date_deadline" in self._fields:
            vals["date_deadline"] = last_wo.date_finished

        if vals:
            self.with_context(mail_notrack=True, from_macro_update=True).write(vals)

    # ============================================================
    # PICKING COMPONENTS UPDATE (via procurement group)
    # ============================================================
    def _update_components_picking_dates(self):
        """
        - scheduled_date = JOURS_AVANCE_COMPOSANTS jours ouvrés avant le
          début fab (matin 07:30), soit six jours
        - date_deadline  = début fab (matin 07:30)
        Recherche pickings via picking_ids (champ natif, robuste toutes versions —
        le procurement group n'existe plus sur mrp.production en v19).
        """
        self.ensure_one()

        if not self.date_start:
            _logger.info("MO %s : pas de date_start, MAJ picking ignorée", self.name)
            return

        start_day = fields.Datetime.to_datetime(self.date_start).date()

        pickings = self.picking_ids.filtered(lambda p: p.state not in ("done", "cancel"))
        if not pickings:
            _logger.info("MO %s : aucun picking associé", self.name)
            return

        # Jamais un bon SORTANT. picking_ids d'un OF remonte les bons du
        # meme groupe d'appro : sur une chaine MTO, la livraison client en
        # fait partie. Le repli « or pickings » ci-dessous la prenait donc
        # avec les autres et la datait 4 jours avant le debut de fabrication
        # — une livraison ramenee AVANT la production qui l'alimente.
        #
        # C'est aussi ce qui rendrait circulaire le controle de replanification
        # depuis que « Livraison reelle le » lui sert de repere : deplacer le
        # bon deplacerait la cible, et plus rien ne bloquerait.
        pickings = pickings.filtered(
            lambda p: p.picking_type_id.code != "outgoing")
        if not pickings:
            _logger.info(
                "MO %s : aucun transfert amont a recaler", self.name)
            return

        comp_pickings = pickings.filtered(
            lambda p: "collect" in (p.picking_type_id.name or "").lower()
            or "compos" in (p.picking_type_id.name or "").lower()
            or "component" in (p.picking_type_id.name or "").lower()
        ) or pickings

        first_wc = self.workorder_ids[:1].workcenter_id if self.workorder_ids else None

        # Reculer de JOURS_AVANCE_COMPOSANTS jours ouvrés depuis le début
        # de fabrication. C'etait 4, et la fin de fab reculait de 6 : les
        # deux nombres etaient permutes (cf. JOURS_SECURITE_LIVRAISON).
        transfer_day = start_day
        for _jour in range(JOURS_AVANCE_COMPOSANTS):
            transfer_day = self._previous_working_day(transfer_day, first_wc)

        scheduled_dt = datetime.combine(transfer_day, time(7, 30))
        deadline_dt = datetime.combine(start_day, time(7, 30))

        _logger.info(
            "MO %s : transfert composants scheduled=%s deadline=%s "
            "(%sj ouvrés avant début fab %s)",
            self.name, scheduled_dt, deadline_dt,
            JOURS_AVANCE_COMPOSANTS, start_day
        )

        vals = {}
        if "scheduled_date" in comp_pickings._fields:
            vals["scheduled_date"] = scheduled_dt
        if "date_deadline" in comp_pickings._fields:
            vals["date_deadline"] = deadline_dt

        if vals:
            comp_pickings.with_context(mail_notrack=True).write(vals)

    # ============================================================
    # CAPACITY RULES HELPER
    # ============================================================
    def _get_effective_duration_hours(self, wo):
        """
        Retourne (duration_hours_effective, nb_resources) pour un workorder.

        IMPORTANT FMA :
        - wo.duration_expected est stocké en MINUTES par Odoo MRP.
          Exemple affiché 4806:00 => 4806 minutes => 80,10 heures.
        - les règles Studio x_capacite_par_poste sont saisies en HEURES
          dans x_studio_dure_min / x_studio_dure_max.
        - on compare donc TOUJOURS duration_expected / 60 avec les seuils Studio.
        - pour la planification calendrier : durée effective = heures brutes / nb ressources.
        - pour la charge macro-planning : la charge reste la durée brute en heures-homme.
        """
        duration_minutes = float(wo.duration_expected or 0.0)
        duration_hours = duration_minutes / 60.0

        wc = wo.workcenter_id
        if not wc:
            _logger.info(
                "CAPACITY_RULE_NO_WC | WO=%s | duration_expected=%.2f min = %.2f h | nb=1",
                wo.name, duration_minutes, duration_hours
            )
            return duration_hours, 1

        try:
            Rule = self.env['x_capacite_par_poste']
        except Exception:
            _logger.info(
                "CAPACITY_RULE_NO_MODEL | WO=%s | wc=%s(%s) | duration_expected=%.2f min = %.2f h | nb=1",
                wo.name, wc.display_name, wc.id, duration_minutes, duration_hours
            )
            return duration_hours, 1

        rules = Rule.search([('x_studio_poste', '=', wc.id)])
        _logger.info(
            "CAPACITY_RULE_SEARCH | WO=%s | wc=%s(%s) | duration_expected=%.2f min = %.2f h | rules_found=%s",
            wo.name, wc.display_name, wc.id, duration_minutes, duration_hours, len(rules)
        )

        # Les seuils sont saisis en heures : on prend la règle la plus spécifique d'abord.
        rules = rules.sorted(lambda r: float(r.x_studio_dure_min or 0.0), reverse=True)

        matched_rule = None
        for rule in rules:
            d_min_h = float(rule.x_studio_dure_min or 0.0)
            d_max_h = float(rule.x_studio_dure_max or 0.0)
            nb_res = max(1, int(rule.x_studio_nbre_ressources or 1))

            _logger.info(
                "CAPACITY_RULE_CHECK | WO=%s | rule=%s | min=%.2f h max=%.2f h | nb=%s | duration=%.2f h",
                wo.name, rule.id, d_min_h, d_max_h, nb_res, duration_hours
            )

            if duration_hours >= d_min_h and (not d_max_h or duration_hours < d_max_h):
                matched_rule = rule
                break

        if not matched_rule:
            _logger.warning(
                "CAPACITY_RULE_NO_MATCH | WO=%s | wc=%s(%s) | duration_expected=%.2f min = %.2f h | nb=1",
                wo.name, wc.display_name, wc.id, duration_minutes, duration_hours
            )
            return duration_hours, 1

        nb_resources = max(1, int(matched_rule.x_studio_nbre_ressources or 1))
        effective_hours = duration_hours / nb_resources

        _logger.info(
            "CAPACITY_RULE_MATCH | WO=%s | wc=%s(%s) | duration_expected=%.2f min = %.2f h | rule=%s min=%s h max=%s h | nb=%s | effective=%.2f h",
            wo.name, wc.display_name, wc.id, duration_minutes, duration_hours,
            matched_rule.id, matched_rule.x_studio_dure_min, matched_rule.x_studio_dure_max,
            nb_resources, effective_hours
        )

        return effective_hours, nb_resources

    # ============================================================
    # WORKING DAYS / CALENDAR HELPERS
    # ============================================================
    def _user_tz(self):
        return pytz.timezone(self.env.user.tz or "UTC")

    def _to_aware(self, dt_naive):
        tz = self._user_tz()
        return dt_naive if dt_naive.tzinfo else tz.localize(dt_naive)

    def _add_working_days_company(self, dt, days):
        cal = self.env.company.resource_calendar_id
        if not cal:
            return dt + timedelta(days=days)
        return cal.plan_days(float(days), dt, compute_leaves=True)

    def _previous_or_same_working_day(self, day, workcenter):
        if not day:
            return day

        d = day
        if not workcenter:
            while d.weekday() >= 5:
                d -= timedelta(days=1)
            return d

        cal = workcenter.resource_calendar_id or self.env.company.resource_calendar_id
        if not cal:
            while d.weekday() >= 5:
                d -= timedelta(days=1)
            return d

        for _jour in range(365):
            start_dt = self._to_aware(datetime.combine(d, time.min))
            end_dt = self._to_aware(datetime.combine(d, time.max))
            intervals = cal._work_intervals_batch(start_dt, end_dt)
            if intervals.get(False):
                return d
            d -= timedelta(days=1)

        return day

    def _previous_working_day(self, day, workcenter):
        d = day - timedelta(days=1)

        if not workcenter:
            while d.weekday() >= 5:
                d -= timedelta(days=1)
            return d

        cal = workcenter.resource_calendar_id or self.env.company.resource_calendar_id
        if not cal:
            while d.weekday() >= 5:
                d -= timedelta(days=1)
            return d

        for _jour in range(365):
            start_dt = self._to_aware(datetime.combine(d, time.min))
            end_dt = self._to_aware(datetime.combine(d, time.max))
            intervals = cal._work_intervals_batch(start_dt, end_dt)
            if intervals.get(False):
                return d
            d -= timedelta(days=1)

        return day - timedelta(days=1)

    def _next_working_day(self, day, workcenter):
        d = day + timedelta(days=1)

        if not workcenter:
            while d.weekday() >= 5:
                d += timedelta(days=1)
            return d

        cal = workcenter.resource_calendar_id or self.env.company.resource_calendar_id
        if not cal:
            while d.weekday() >= 5:
                d += timedelta(days=1)
            return d

        for _jour in range(365):
            start_dt = self._to_aware(datetime.combine(d, time.min))
            end_dt = self._to_aware(datetime.combine(d, time.max))
            intervals = cal._work_intervals_batch(start_dt, end_dt)
            if intervals.get(False):
                return d
            d += timedelta(days=1)

        return day + timedelta(days=1)

    def _morning_dt(self, day, workcenter):
        start_hour = 7.5  # fallback 07:30
        cal = workcenter.resource_calendar_id or self.env.company.resource_calendar_id
        if cal and cal.attendance_ids:
            weekday = day.weekday()
            attend = cal.attendance_ids.filtered(lambda a: int(a.dayofweek) == weekday).sorted("hour_from")
            if attend:
                start_hour = attend[0].hour_from

        h = int(start_hour)
        m = int((start_hour - h) * 60)
        return datetime.combine(day, time(h, m))

    def _evening_dt(self, day, workcenter):
        end_hour = 17.0  # fallback 17:00
        cal = workcenter.resource_calendar_id or self.env.company.resource_calendar_id
        if cal and cal.attendance_ids:
            weekday = day.weekday()
            attend = cal.attendance_ids.filtered(lambda a: int(a.dayofweek) == weekday).sorted("hour_to")
            if attend:
                end_hour = attend[-1].hour_to

        h = int(end_hour)
        m = int((end_hour - h) * 60)
        return datetime.combine(day, time(h, m))

    # ============================================================
    # AJOUT : RECALCUL AUTO DES DATES LORS DE MODIFICATION DE L'OF
    # ============================================================

    def write(self, vals):
        """Intercepte les changements de dates de l'OF.

        RECALCUL MACRO DÉSACTIVÉ À L'ENREGISTREMENT (correction perf v2).
        Le recalcul se fait désormais :
          - via le bouton « Replanifier » sur le formulaire OF,
          - via le cron 3×/jour (8h, 12h, 18h) mrp_macro_cron_replan_all.

        Seule la synchronisation date_deadline ← « Fin de fab » reste
        immédiate (opération légère, pas de calcul de calendrier).
        """
        # Détecter changement de dates
        date_start_changed = 'date_start' in vals
        date_finished_changed = 'date_finished' in vals or 'date_deadline' in vals
        # « Fin de fab » est macro_forced_end ; la date Studio n'en est plus
        # que le miroir. Les deux entrees declenchent la meme synchronisation.
        fin_fab_changed = 'macro_forced_end' in vals
        x_end_changed = ('x_studio_date_fin' in vals
                         or 'x_studio_date_de_fin' in vals
                         or fin_fab_changed)

        x_end_input = None
        if x_end_changed:
            x_end_input = (vals.get('x_studio_date_fin')
                           or vals.get('x_studio_date_de_fin')
                           or vals.get('macro_forced_end'))
            try:
                if isinstance(x_end_input, datetime):
                    x_end_input = x_end_input.date()
                elif isinstance(x_end_input, str):
                    x_end_input = fields.Date.to_date(x_end_input)
            except Exception:
                x_end_input = None

        if date_start_changed or date_finished_changed or x_end_changed:
            _logger.debug("MRP PRODUCTION WRITE — OF: %s dates modifiées (recalcul différé)", self.mapped('name'))

        # ── Appel standard ──────────────────────────────────────────────────
        res = super().write(vals)

        # ── Sync légère : date_deadline ← « Fin de fab » ────────────────────
        # (pas de recalcul macro ici — sera fait au prochain cron / bouton)
        if x_end_changed                 and not self.env.context.get('skip_macro_recalc')                 and not self.env.context.get('from_macro_update'):
            for production in self:
                try:
                    x_end = x_end_input or production._date_fin_de_fab()
                    if not x_end:
                        continue

                    # Miroir : la date Studio suit « Fin de fab », jamais
                    # l'inverse. Sans quoi les deux divergent des la premiere
                    # correction manuelle, et le calcul repart de l'ancienne.
                    if (fin_fab_changed
                            and 'x_studio_date_de_fin' not in vals
                            and 'x_studio_date_de_fin' in production._fields
                            and production.x_studio_date_de_fin != x_end):
                        production.with_context(
                            skip_macro_recalc=True,
                            from_macro_update=True,
                            mail_notrack=True,
                        ).write({'x_studio_date_de_fin': x_end})

                    wos = production.workorder_ids.sorted(lambda w: (w.operation_id.sequence, w.id))
                    last_wc = wos[-1].workcenter_id if wos else False
                    end_dt = production._evening_dt(x_end, last_wc) if last_wc                         else datetime.combine(x_end, time(17, 0))
                    production.with_context(
                        skip_macro_recalc=True,
                        from_macro_update=True,
                        mail_notrack=True,
                    ).write({'date_deadline': end_dt, 'date_finished': end_dt})
                except Exception as e:
                    _logger.error("Synchro date_deadline OF %s : %s", production.name, str(e))

        return res

    def action_replanifier(self):
        """Bouton « Replanifier » sur le formulaire OF.

        Recalcule les dates macro de tous les workorders en rétroplanning
        et met à jour le cache charge. Ouvre le wizard de prévisualisation
        si le module mrp_replan_workorder_popup est installé, sinon
        applique directement.
        """
        self.ensure_one()
        self._resequence_workorders_from_workcenter_code()
        # Déléguer au popup si disponible
        if hasattr(self, 'action_open_replan_preview'):
            return self.action_open_replan_preview()

        # Fallback : application directe sans prévisualisation
        workorders = self._get_replannable_workorders_from_date_fin()
        if not workorders:
            raise UserError(_("Aucune opération non commencée à replanifier sur cet OF."))

        fixed_end_dt = (
            getattr(self, 'macro_forced_end', False)
            or self.date_deadline
            or getattr(self, 'date_finished', False)
        )
        if not fixed_end_dt:
            raise UserError(_("Aucune date de fin définie sur l'OF."))

        ctx = self.with_context(skip_macro_recalc=True)
        ctx._recalculate_macro_backward(workorders, end_dt=fixed_end_dt)
        ctx.apply_macro_to_workorders_dates()
        ctx._update_mo_dates_from_macro(forced_end_dt=fixed_end_dt)
        ctx._update_components_picking_dates()
        self._refresh_charge_cache_for_production()
        return True

    def _refresh_charge_cache_for_production(self):
        """Rafraichit les caches Macro Planning apres planification d'un OF.

        Ordre important : charge d'abord, puis capacite.
        La capacite ajoute ensuite les lignes a 0 h pour les postes charges sans ressource.
        """
        try:
            if 'mrp.workorder.charge.cache' in self.env:
                self.env['mrp.workorder.charge.cache'].refresh()
            if 'mrp.capacite.cache' in self.env:
                self.env['mrp.capacite.cache'].refresh()
        except Exception as e:
            _logger.error("Erreur refresh caches macro planning OF %s : %s", self.mapped('name'), e)
        return True

    @api.model
    def cron_replan_all_productions(self):
        """
        Recalcule les dates macro à 13h et 18h pour tous les OF non programmés.
        Source de fin : « Fin de fab » (macro_forced_end, repli date Studio).
        """
        import traceback
        from datetime import datetime as dt_now

        _logger.info("=" * 60)
        _logger.info("CRON REPLAN START : %s", dt_now.now().strftime('%d/%m/%Y %H:%M'))
        _logger.info("=" * 60)

        productions = self.search([('state', 'not in', ('done', 'cancel'))])
        stats = {'traites': 0, 'ignores': 0, 'erreurs': 0}

        for mo in productions:
            try:
                if mo._is_really_programmed():
                    _logger.info("CRON | %s ignoré (déjà programmé)", mo.name)
                    stats['ignores'] += 1
                    continue

                x_end = mo._date_fin_de_fab()
                if not x_end:
                    _logger.info("CRON | %s ignoré (pas de date « Fin de fab »)", mo.name)
                    stats['ignores'] += 1
                    continue

                mo._resequence_workorders_from_workcenter_code()
                mo.with_context(skip_macro_recalc=True).compute_macro_schedule_from_date_fin()
                mo.with_context(skip_macro_recalc=True, mail_notrack=True)._update_components_picking_dates()
                mo._refresh_charge_cache_for_production()
                stats['traites'] += 1
                _logger.info("CRON | %s OK", mo.name)
            except Exception as e:
                stats['erreurs'] += 1
                _logger.error("CRON | %s ERREUR %s\n%s", mo.name, str(e), traceback.format_exc())

        try:
            if 'mrp.workorder.charge.cache' in self.env:
                self.env['mrp.workorder.charge.cache'].refresh()
            if 'mrp.capacite.cache' in self.env:
                self.env['mrp.capacite.cache'].refresh()
            if 'mrp.capacity.week' in self.env and hasattr(self.env['mrp.capacity.week'], 'cron_recompute_absences'):
                self.env['mrp.capacity.week'].cron_recompute_absences()
        except Exception as e:
            _logger.error("CRON refresh erreur : %s", e)

        _logger.info("CRON REPLAN END | %s traités | %s ignorés | %s erreurs", stats['traites'], stats['ignores'], stats['erreurs'])
        _logger.info("=" * 60)
        return True

    def _get_macro_target_date(self):
        """Retourne (delivery_dt, sale_order) pour le recalcul macro.

        Priorité : so_date_livraison_reelle > commitment_date >
        so_date_de_livraison_prevu > date_deadline

        On vise « Livraison réelle le », c'est-à-dire la date PLANIFIÉE du
        bon de livraison — celle que le client aura vraiment. Elle part égale
        à l'engagement, puis suit le magasin : un bon validé qui laisse un
        reliquat, un reliquat replanifié, une livraison renégociée. C'est
        contre elle qu'il faut se demander si un décalage passe, pas contre
        une promesse que la réalité a déjà corrigée.

        commitment_date reste en second, pour la commande qui n'a pas encore
        de bon : rien d'autre ne dit alors ce qui est engagé.

        Ce champ n'est PAS celui qui posait problème avant. L'ancien premier
        choix, so_date_de_livraison_prevu, recevait deux choses à la fois —
        le calcul délai + BPE et la date planifiée du BL — sans qu'on puisse
        savoir laquelle. so_date_livraison_reelle ne porte qu'une seule
        notion, et le planning n'écrit jamais dessus : il lui est interdit
        de toucher un bon SORTANT, sans quoi le contrôle se comparerait à sa
        propre sortie et ne bloquerait plus jamais.
        """
        self.ensure_one()
        sale_order = False
        # procurement_group_id n'existe plus sur mrp.production en v19 —
        # on utilise sale_line_id (sale_mrp), présent en v18 comme en v19.
        if 'sale_line_id' in self._fields and self.sale_line_id:
            sale_order = self.sale_line_id.order_id
        elif 'procurement_group_id' in self._fields and self.procurement_group_id:
            sale_order = self.env['sale.order'].search([
                ('procurement_group_id', '=', self.procurement_group_id.id)
            ], limit=1)
        # Pas de SO → fallback via x_studio_mtn_mrp_sale_order
        if not sale_order:
            sale_order = getattr(self, 'x_studio_mtn_mrp_sale_order', False)

        delivery_dt = False
        if sale_order:
            # Priorité 1 : « Livraison réelle le », la date planifiée du BL
            reelle = getattr(sale_order, "so_date_livraison_reelle", False)
            if reelle:
                delivery_dt = fields.Datetime.to_datetime(reelle)
            # Priorité 2 : l'engagement, tant qu'aucun bon n'existe
            if not delivery_dt and sale_order.commitment_date:
                delivery_dt = fields.Datetime.to_datetime(
                    sale_order.commitment_date)
            # Priorité 3 : l'ancien champ, en dernier recours
            if not delivery_dt:
                raw = (
                    getattr(sale_order, 'so_date_de_livraison_prevu', False)
                    or getattr(sale_order, 'x_studio_date_de_livraison_prevu', False)
                )
                if raw:
                    delivery_dt = fields.Datetime.to_datetime(raw)

        # Priorité 3 : date_deadline de l'OF
        if not delivery_dt and self.date_deadline:
            delivery_dt = fields.Datetime.to_datetime(self.date_deadline)
        # Priorité 4 : date_finished de l'OF
        if not delivery_dt and getattr(self, 'date_finished', False):
            delivery_dt = fields.Datetime.to_datetime(self.date_finished)

        return delivery_dt, sale_order

    def _is_macro_batch_eligible(self):
        self.ensure_one()
        active_wos = self.workorder_ids.filtered(
            lambda w: w.state not in ("done", "cancel")
        )
        if not active_wos:
            return False
        started_wos = active_wos.filtered(
            lambda w: w.state == "progress"
            or bool(w.date_start)
            or bool(w.duration)
            or bool(w.qty_produced)
        )
        return not bool(started_wos)

    @api.model
    def action_batch_recompute_macro_not_started(
            self, security_days=JOURS_SECURITE_LIVRAISON):
        productions = self.search([("state", "in", ["confirmed", "progress"])])
        treated = 0
        skipped_started = 0
        skipped_no_target = 0
        errors = []

        for mo in productions:
            try:
                if not mo._is_macro_batch_eligible():
                    skipped_started += 1
                    continue
                delivery_dt, sale_order = mo._get_macro_target_date()
                if not delivery_dt:
                    skipped_no_target += 1
                    continue
                mo.compute_macro_schedule_from_sale(
                    sale_order or mo, security_days=security_days
                )
                treated += 1
            except Exception as e:
                errors.append(f"OF {mo.name} : {e}")
                _logger.exception("Batch replan OF %s", mo.name)

        msg = (
            f"✅ {treated} OF replanifiés | "
            f"⏭ {skipped_started} ignorés (démarrés) | "
            f"⚠️ {skipped_no_target} sans date | "
            f"❌ {len(errors)} erreurs"
        )
        return {
            "treated": treated,
            "skipped_started": skipped_started,
            "skipped_no_target": skipped_no_target,
            "errors": errors,
            "message": msg,
        }


    # ── Popup de prévisualisation replanification ─────────────────────────────

    def action_open_replan_preview(self):
        import json
        self.ensure_one()
        from odoo.exceptions import UserError
        workorders = self._get_replannable_workorders_from_date_fin()
        if not workorders:
            raise UserError(_("Aucune opération non commencée à recalculer."))

        payload = self._build_replan_preview_payload()
        wiz = self.env["mrp.replan.preview.wizard"].create({
            "production_id": self.id,
            "preview_json": json.dumps(payload, default=str),
            "summary_html": self._render_replan_preview_html(payload),
        })
        return {
            "type": "ir.actions.act_window",
            "name": _("Prévisualisation replanification"),
            "res_model": "mrp.replan.preview.wizard",
            "res_id": wiz.id,
            "view_mode": "form",
            "target": "new",
        }

    def action_replan_operations(self):
        return self.action_open_replan_preview()

    def _build_replan_preview_payload(self):
        from odoo.exceptions import UserError, ValidationError
        self.ensure_one()

        # Fin de fab : la meme source que le calcul qui suivra le clic OK.
        x_end = self._date_fin_de_fab()
        if not x_end:
            raise UserError(_("La date « Fin de fab » n'est pas renseignée sur l'OF."))

        workorders = self._get_replannable_workorders_from_date_fin()
        if not workorders:
            raise UserError(_("Aucune opération non commencée à replanifier."))

        self._resequence_workorders_from_workcenter_code()
        workorders = workorders.sorted(lambda w: (w.op_sequence or 9999, w.id))

        # Date de livraison client
        delivery_dt, sale_order = self._get_macro_target_date()

        # Blocage immédiat si retard
        if delivery_dt:
            delivery_date = delivery_dt.date() if hasattr(delivery_dt, 'date') else delivery_dt
            if x_end > delivery_date:
                days_late = (x_end - delivery_date).days
                raise ValidationError(_(
                    "⚠️ BLOCAGE : La date de fin de fabrication dépasse la date de livraison client !\n\n"
                    "Date de fin fab :    %s\n"
                    "Date de livraison :  %s\n"
                    "Retard :             %d jours\n\n"
                    "Modifiez la date de fin ou négociez la date de livraison avant de replanifier."
                ) % (
                    x_end.strftime('%d/%m/%Y'),
                    delivery_date.strftime('%d/%m/%Y'),
                    days_late,
                ))

        def _fmt(dt):
            if not dt:
                return "-"
            try:
                if hasattr(dt, 'strftime'):
                    return dt.strftime('%d/%m/%Y')
                d = str(dt)[:10].split('-')
                return f"{d[2]}/{d[1]}/{d[0]}"
            except Exception:
                return str(dt)[:10]

        # Calcul à sec des dates pour le popup (sans écrire en base)
        end_fab_day = x_end
        last_wc = workorders[-1].workcenter_id
        current_end_day = self._previous_or_same_working_day(end_fab_day, last_wc)
        first_start_day = None

        for wo in workorders.sorted(
            lambda w: (w.op_sequence or 9999, w.id), reverse=True
        ):
            wc = wo.workcenter_id
            if not wc:
                continue
            cal = wc.resource_calendar_id or self.env.company.resource_calendar_id
            hours_per_day = cal.hours_per_day or 7.8
            duration_hours, ignored_nb_resources = self._get_effective_duration_hours(wo)
            required_days = max(1, int(math.ceil(duration_hours / hours_per_day)))
            last_day = self._previous_or_same_working_day(current_end_day, wc)
            first_day = last_day
            for day_idx in range(required_days - 1):
                first_day = self._previous_working_day(first_day, wc)
            first_start_day = first_day
            current_end_day = self._previous_working_day(first_day, wc)

        # Date début OF
        first_wc = workorders[0].workcenter_id
        new_start = self._morning_dt(first_start_day, first_wc) if first_start_day else None

        # Date transfert = JOURS_AVANCE_COMPOSANTS jours ouvrés avant début
        # fab. L'apercu de replanification refaisait ce calcul avec son
        # propre 4 : il annoncait donc une date de transfert que
        # _update_components_picking_dates n'ecrivait pas.
        transfer_day = first_start_day
        if transfer_day:
            for transfer_idx in range(JOURS_AVANCE_COMPOSANTS):
                transfer_day = self._previous_working_day(transfer_day, first_wc)

        # Commandes d'achat liées à l'OF
        # Objectif : afficher 1 ligne par commande d'achat dans le popup,
        # sans afficher le détail des lignes d'achat.
        #
        # On délègue à la méthode native _get_purchase_orders() (module
        # purchase_mrp) : elle sait retrouver les PO via move_raw_ids /
        # move_orig_ids / purchase_line_id, ce qui reste valable en v18
        # comme en v19 (contrairement à procurement_group_id, supprimé en
        # v19). Elle est en plus surchargée par fma_laquage_subcontracting
        # pour inclure les achats de laquage.
        purchase_orders = self.env["purchase.order"]
        try:
            purchase_orders = self._get_purchase_orders()
        except AttributeError:
            purchase_orders = self.env["purchase.order"]

        # Filet de sécurité si la méthode native ne trouve rien (ex. module
        # purchase_mrp absent) : recherche par origine.
        if not purchase_orders and self.name:
            try:
                purchase_orders = self.env["purchase.order"].search([("origin", "ilike", self.name)])
            except Exception:
                pass

        # Complément : PO créés manuellement (hors chaîne d'approvisionnement,
        # donc invisibles pour _get_purchase_orders()) mais rattachés au même
        # projet/affaire que le SO via le champ d'en-tête x_studio_projet_du_so.
        if (
            sale_order
            and 'x_studio_projet' in sale_order._fields
            and sale_order.x_studio_projet
            and 'x_studio_projet_du_so' in self.env['purchase.order']._fields
        ):
            try:
                purchase_orders |= self.env["purchase.order"].search([
                    ("x_studio_projet_du_so", "=", sale_order.x_studio_projet.id),
                ])
            except Exception:
                pass

        po_data = []
        for po in purchase_orders:
            planned_dates = po.order_line.filtered(lambda line: line.date_planned).mapped("date_planned")
            planned_date = min(planned_dates) if planned_dates else False

            # Fallback si une customisation porte aussi la date au niveau de la commande.
            if not planned_date and "date_planned" in po._fields:
                planned_date = po.date_planned

            po_data.append({
                "name": po.name or "",
                "partner": po.partner_id.display_name or "",
                "date_planned": str(planned_date)[:10] if planned_date else "",
            })

        return {
            "production_name": self.display_name or self.name or "",
            "date_fin_fab": _fmt(x_end),
            "date_start": _fmt(new_start),
            "transfer_date": _fmt(datetime.combine(transfer_day, time(7, 30)) if transfer_day else None),
            "date_livraison": _fmt(delivery_dt) if delivery_dt else "-",
            "retard": False,  # déjà bloqué au-dessus si retard
            "purchase_orders": po_data,
        }

    def _render_replan_preview_html(self, payload):
        def _fmt_date(dt_str):
            if not dt_str:
                return "-"
            try:
                d = str(dt_str)[:10].split('-')
                return f"{d[2]}/{d[1]}/{d[0]}"
            except Exception:
                return str(dt_str)[:10]

        po_rows = ""
        for po in payload.get("purchase_orders", []):
            po_rows += """
                <tr>
                    <td>{name}</td>
                    <td>{partner}</td>
                    <td>{date_planned}</td>
                </tr>
            """.format(
                name=po.get("name", "") or "",
                partner=po.get("partner", "") or "",
                date_planned=_fmt_date(po.get("date_planned", "")),
            )
        if not po_rows:
            po_rows = '<tr><td colspan="3" style="color:#888">Aucun PO lié</td></tr>'

        retard_html = ""
        if payload.get("retard"):
            retard_html = """
                <div style="background:#fff3cd;border:1px solid #ffc107;border-radius:4px;padding:8px;margin:8px 0">
                    ⚠️ <b>Attention : la fin de fabrication dépasse la date de livraison client !</b>
                </div>
            """

        return """
            <div style="font-size:14px; line-height:2.0">
                <p><b>OF :</b> {production_name}</p>
                <hr/>
                <p><b>🏁 Date de fin fab :</b> <span style="color:#555"><b>{date_fin_fab}</b></span></p>
                <p><b>📅 Début fabrication :</b> <span style="color:#1a7abf;font-size:16px"><b>{date_start}</b></span></p>
                <p><b>🚚 Transfert composants :</b> <span style="color:#1a7abf"><b>{transfer_date}</b></span></p>
                <p><b>📦 Livraison client :</b> <span style="color:{livraison_color}"><b>{date_livraison}</b></span></p>
                {retard_html}
                <br/>
                <b>Commandes d'achat liées</b>
                <table class="table table-sm table-bordered" style="margin-top:8px">
                    <thead style="background:#f5f5f5">
                        <tr><th>N° PO</th><th>Fournisseur</th><th>Date prévue</th></tr>
                    </thead>
                    <tbody>{po_rows}</tbody>
                </table>
            </div>
        """.format(
            production_name=payload.get("production_name", "-") or "-",
            date_fin_fab=payload.get("date_fin_fab", "-") or "-",
            date_start=payload.get("date_start", "-") or "-",
            transfer_date=payload.get("transfer_date", "-") or "-",
            date_livraison=payload.get("date_livraison", "-") or "-",
            livraison_color="#dc3545" if payload.get("retard") else "#28a745",
            retard_html=retard_html,
            po_rows=po_rows,
        )

    def action_apply_replan_preview(self, payload=None):
        """Appelé au clic OK du popup de prévisualisation."""
        self.ensure_one()
        self.compute_macro_schedule_from_date_fin()
        return True

    def _apply_replan_real(self, payload=None):
        return self.action_apply_replan_preview(payload)
