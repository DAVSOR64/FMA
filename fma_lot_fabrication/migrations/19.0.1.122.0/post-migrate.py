# -*- coding: utf-8 -*-
"""Defait les OF de quincaillerie nes le 21/12/2026 (22/12/2026).

CE QU'ELLE REPARE. La consigne du 21/12 creait un OF de quincaillerie par
lot, qui adoptait les composants des OF d'assemblage. Le metier n'en veut
aucun : il veut UN TRANSFERT de quincaillerie par lot, ce qui n'est pas la
meme chose — le magasin prepare un bon, il ne declare pas un ordre.

ELLE EST SURE PARCE QUE RIEN N'A ETE RECREE. Chaque composant deplace avait
garde son OF d'assemblage d'origine dans ``fma_of_origine_id`` : on le lui
rend, et l'ordre vide est annule. Le chainage des mouvements — collecte,
achat, reception — n'a jamais ete rompu, donc rien n'est rachete.

CE QU'ELLE NE TOUCHE PAS, et qu'elle ECRIT DANS LE LOG plutot que de forcer :
un composant deja preleve, un ordre deja lance. Ces lots restent a regarder
a la main — ils sont nommes dans le log.

ELLE REMET AUSSI LES KITS ASSEMBLAGE EN PHANTOM, et c'est le point qui fait
que « modifier le kit met a jour l'OF » refonctionne. Le 21/12 les a passes
« normal » EN BASE : livrer le code corrige ne suffit pas, car
``_fma_of_du_kit()`` ne remonte du kit vers l'OF qui l'eclate que si le kit
est phantom. Tant que la colonne vaut « normal », corriger la quincaillerie
ne recale rien. Le type est donc remis en SQL — aucun calcul declenche, donc
aucun recalage de masse sur la base entiere —, puis les OF de ces kits-la,
et d'eux seuls, sont recales une fois pour recevoir les composants eclates
a la place de la ligne « KIT Assemblage ».
"""
import logging

_logger = logging.getLogger(__name__)


def _remettre_les_kits_en_phantom(env):
    """Rend phantom les KIT Assemblage passes « normal » le 21/12.

    L'ecriture est faite en SQL VOLONTAIREMENT : par l'ORM, elle appellerait
    ``_set_outdated_bom_in_productions()`` kit par kit pendant la migration,
    donc un recalage en pleine montee de version. On pose la colonne, puis on
    recale nous-memes, une fois, en le voyant passer dans le log.
    """
    Bom = env["mrp.bom"]
    kits = Bom.search([
        ("product_tmpl_id.fma_kit_affaire", "=", "assemblage"),
        ("type", "=", "normal"),
    ])
    if not kits:
        _logger.info("KIT Assemblage : aucun n'est reste en « normal ».")
        return Bom.browse()
    env.cr.execute(
        "UPDATE mrp_bom SET type = 'phantom' WHERE id IN %s",
        (tuple(kits.ids),))
    env.invalidate_all()
    _logger.info(
        "KIT Assemblage remis en phantom (%s) : %s", len(kits),
        ", ".join(kits.mapped("product_tmpl_id.display_name")))
    return kits


def _recaler_les_of_des_kits(env, kits):
    """Recale UNE fois les OF que ces kits pilotent, et dit ce qui resiste.

    UN SAVEPOINT PAR KIT, et aucune exception ne remonte. Recaler un OF
    reecrit ses composants, donc declenche l'approvisionnement de ceux qui
    s'ajoutent : c'est une cascade longue, qui traverse tout le code achat.
    Si elle casse sur UNE affaire, les autres doivent passer et la montee de
    version doit aboutir — le 22/12/2026, une erreur a ce point precis a
    empeche le registre de charger, c'est-a-dire mis la production a terre.
    Une reparation qui echoue se reprend ; un Odoo qui ne demarre plus, non.
    """
    for kit in kits:
        nom = kit.product_tmpl_id.display_name
        try:
            with env.cr.savepoint():
                ordres = kit._fma_of_du_kit()
                if not ordres:
                    continue
                # _fma_dire_of_fige repasse par message_post, mais on ecrit
                # AUSSI dans le log : pendant une migration, personne ne
                # regarde un fil de discussion.
                for ordre in ordres.filtered(lambda p: p._fma_of_fige()):
                    _logger.warning(
                        "OF deja lance, NON recale — a reprendre a la main : "
                        "%s (kit %s)", ordre.name, nom)
                touches = kit._fma_recaler_les_of()
                if touches:
                    _logger.info(
                        "Kit %s : OF recale(s) — %s", nom,
                        ", ".join(touches.mapped("name")))
        except Exception:  # noqa: BLE001 — jamais fatal, cf. docstring
            env.invalidate_all()
            _logger.exception(
                "Kit %s : le recalage a echoue, il est ANNULE pour ce kit "
                "seul. Le type phantom, lui, est pose : « Recalculer "
                "l'affaire » depuis la commande finira le travail.", nom)


def _defaire_les_of_de_quincaillerie(env):
    """Rend les composants a leur OF d'assemblage et annule l'ordre vide."""
    Production = env["mrp.production"]
    ordres = Production.search([
        ("lot_production_type", "=", "quincaillerie"),
        ("state", "not in", ("done", "cancel")),
    ])
    if not ordres:
        _logger.info("Aucun OF de quincaillerie : rien a defaire.")
        return

    rendus, bloques = 0, []
    for ordre in ordres:
        for mouvement in ordre.move_raw_ids:
            if mouvement.state in ("done", "cancel") or mouvement.picked:
                bloques.append("%s / %s (mouvement pris ou termine)" % (
                    ordre.name, mouvement.product_id.display_name))
                continue
            origine = mouvement.fma_of_origine_id
            if not origine or origine.state in ("done", "cancel"):
                bloques.append("%s / %s (sans OF d'origine exploitable)" % (
                    ordre.name, mouvement.product_id.display_name))
                continue
            mouvement.write({
                "raw_material_production_id": origine.id,
                "fma_of_origine_id": False,
            })
            rendus += 1

    ordres.invalidate_recordset(["move_raw_ids"])
    a_annuler = ordres.filtered(
        lambda p: p.state not in ("progress", "to_close", "done")
        and not p.move_raw_ids.filtered(
            lambda m: m.state not in ("done", "cancel")))
    if a_annuler:
        a_annuler.action_cancel()

    restants = ordres - a_annuler
    _logger.info(
        "OF de quincaillerie defaits : %s composant(s) rendu(s) a leur OF "
        "d'assemblage, %s ordre(s) annule(s), %s ordre(s) laisse(s) en "
        "place : %s",
        rendus, len(a_annuler), len(restants),
        ", ".join(restants.mapped("name")) or "aucun")
    for ligne in bloques:
        _logger.warning("Quincaillerie non rendue — %s", ligne)


def migrate(cr, version):
    from odoo import api, SUPERUSER_ID
    env = api.Environment(cr, SUPERUSER_ID, {})
    # D'ABORD defaire les ordres, ENSUITE recaler : recaler un OF d'affaire
    # dont les composants sont encore portes par un OF de quincaillerie les
    # recreerait en double.
    try:
        with env.cr.savepoint():
            _defaire_les_of_de_quincaillerie(env)
    except Exception:  # noqa: BLE001 — jamais fatal, cf. l'en-tete
        env.invalidate_all()
        _logger.exception(
            "Les OF de quincaillerie n'ont PAS ete defaits ; la montee de "
            "version continue. Lancez « Restructurer par lot » sur les lots "
            "concernes.")
    # L'UPDATE du type n'est PAS dans un savepoint qu'on pourrait perdre :
    # c'est lui, et lui seul, qui remet en marche le report des corrections
    # de kit sur les OF. Il ne depend d'aucun calcul, donc il ne peut pas
    # echouer pour les raisons qui font echouer un recalage.
    kits = _remettre_les_kits_en_phantom(env)
    if kits:
        _recaler_les_of_des_kits(env, kits)
