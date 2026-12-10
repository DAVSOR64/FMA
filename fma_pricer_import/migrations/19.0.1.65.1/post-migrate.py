# -*- coding: utf-8 -*-
"""Retablir les lots que la reprise des nomenclatures a recalcules.

CE QU'IL FAUT REPARER. Du 02/12 au 09/12/2026, « Generer les OF » a
recalcule les barres du besoin matiere a partir des nomenclatures de debit,
des un centimetre d'ecart avec les metres de LOGIKAL. L'arrondi des
nomenclatures suffisait a franchir ce seuil, et le recalcul se faisait au
quotient — metres divises par longueur de barre —, qui ignore le groupement
des coupes du plan de coupe. Sur A26-03-01194/1, 12 barres de TGY1202 sont
devenues 10 et 6 de TGY1208 sont devenues 5, sans que personne n'ait touche
a ces nomenclatures. Avant le 08/12, le meme recalcul ajoutait au contraire
des barres en trop.

CE QUE CETTE MIGRATION FAIT, DANS CET ORDRE :

1. elle donne une BASE a toutes les lignes de besoin matiere. Les lots
   importes avant le 09/12 n'ont pas de pricer_qty : faute de mieux, c'est
   leur quantite du jour qui en tient lieu ;

2. elle RETABLIT les lots que la reprise a touches, en relisant son propre
   rapport dans le fil du lot. Le rapport dit « 12.0 → 10.0 barre(s),
   64.000 → 63.000 m » : le premier message qui cite un article porte donc
   l'etat d'AVANT, et c'est la base LOGIKAL qu'on cherche. On y remet aussi
   la quantite et les metres : sans cela, la base dirait 12 barres et le
   besoin en afficherait 10, et le nouvel ajustement — qui ne touche que
   l'ecart — ne les ramenerait jamais ;

3. elle pose le REPERE des nomenclatures, qui n'existait pas avant le
   09/12. Pour les lots retablis, c'est la mesure de LOGIKAL, a ceci pres
   que l'arrondi des nomenclatures ne doit pas passer pour une modification
   (cf. PRES_DE_L_ARRONDI). Pour les autres, c'est ce que leurs
   nomenclatures demandent aujourd'hui : on fige l'etat du jour, et l'ecart
   part de zero ;

4. elle relance l'ajustement sur les lots retablis dont l'OF de debit n'est
   pas encore sorti. Leurs barres repartent alors de LOGIKAL, et ne bougent
   que de l'ecart reel des nomenclatures ;

5. elle NE TOUCHE PAS AUX BARRES des lots dont l'OF de debit est deja
   sorti ou termine. Leurs composants sont figes, et les achats peuvent etre
   partis : les corriger par-dessous serait pire que le mal. Chacun recoit
   une note « A verifier » dans son fil et une activite a faire, avec le
   detail article par article.

LE REPERE, LUI, EST POSE SUR TOUS LES LOTS VIVANTS, OF de debit sorti ou
non. Il ne pilote rien aujourd'hui, mais une ligne sans repere serait lue
plus tard comme un profile dont la nomenclature vient d'apparaitre : l'ecart
vaudrait TOUS ses metres, et les barres doubleraient. Le cas se presenterait
des qu'un OF de debit serait annule, ce qui arrive. Le code tient la meme
garde de son cote (cf. _plan_ajustement_barres).

cf. docs/pilotage/regle-barres-lot.md
"""
import html
import logging
import re

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

#: Les messages de la reprise, telle qu'elle existait du 02/12 au 09/12.
TITRE_REPRISE = "Besoin matière repris des nomenclatures de débit"

#: Depuis quand la reprise tournait. Avant cette date, aucun lot n'a pu
#: etre recalcule : inutile de relire tout l'historique du fil.
DEPUIS = "2026-12-02 00:00:00"

#: « TGY1202 : 12.0 → 10.0 barre(s), 64.000 → 63.000 m ». Le motif ne
#: s'ancre pas sur la fin de ligne : depuis le 09/12, le rapport ajoute
#: « (LOGIKAL : ..., nomenclature : ...) » derriere, et ces messages-la
#: doivent se lire aussi.
RE_AJUSTEE = re.compile(
    r"^(?P<article>.+?) : (?P<avant>[0-9.,]+) → (?P<apres>[0-9.,]+) "
    r"barre\(s\), (?P<mav>[0-9.,]+) → (?P<map>[0-9.,]+) m")

#: « CZ20007 : retire des nomenclatures, ses 1.0 barre(s) quittent... »
RE_RETIREE = re.compile(
    r"^(?P<article>.+?) : retiré des nomenclatures, "
    r"ses (?P<nb>[0-9.,]+) barre\(s\)")

#: Au-dela de quoi un ecart entre la mesure de LOGIKAL et celle des
#: nomenclatures n'est plus un arrondi. Les deux ne tombent jamais
#: exactement juste — 64,000 m au plan de coupe, 64,03 a la nomenclature —,
#: et prendre la mesure de LOGIKAL comme repere ferait passer ces 3 cm pour
#: une modification, donc une barre de plus. Les deux conditions valent
#: ensemble : 5 cm en valeur absolue ET 0,5 % des metres.
PRES_DE_L_ARRONDI_M = 0.05
PRES_DE_L_ARRONDI_RATIO = 0.005

BALISE = re.compile(r"<[^>]+>")
SAUT = re.compile(r"(?i)<br\s*/?>")


def _lignes_du_corps(corps):
    """Les lignes de texte d'un message HTML, balises retirees."""
    # ODOO ECHAPPE UN CORPS POSTE EN str : « <b> » y est stocke
    # « &lt;b&gt; », et les sauts de ligne avec. On desechappe donc D'ABORD,
    # jusqu'a ce que plus rien ne change, et on coupe ensuite — sinon tout le
    # rapport tient sur une seule ligne et aucun motif ne s'y reconnait.
    texte = corps or ""
    for _tour in range(3):
        clair = html.unescape(texte)
        if clair == texte:
            break
        texte = clair
    texte = SAUT.sub("\n", texte)
    texte = BALISE.sub("\n", texte)
    return [ligne.strip() for ligne in texte.split("\n") if ligne.strip()]


def _nombre(texte):
    try:
        return float((texte or "0").replace(",", "."))
    except ValueError:
        return 0.0


def _lire_les_reprises(env):
    """``{lot: {"ajustees": {...}, "retirees": {...}}}``, du plus ancien.

    Pour un article cite par PLUSIEURS messages — la reprise a pu tourner a
    chaque generation —, c'est le PREMIER qui compte : lui seul a vu l'etat
    d'avant. D'ou setdefault, et la lecture par id croissant.
    """
    messages = env["mail.message"].search(
        [("model", "=", "fma.lot.fabrication"),
         ("body", "like", TITRE_REPRISE),
         ("date", ">=", DEPUIS)],
        order="id asc")
    par_lot = {}
    for message in messages:
        lot = env["fma.lot.fabrication"].browse(message.res_id).exists()
        if not lot:
            continue
        trace = par_lot.setdefault(lot, {"ajustees": {}, "retirees": {}})
        for ligne in _lignes_du_corps(message.body):
            trouve = RE_AJUSTEE.match(ligne)
            if trouve:
                trace["ajustees"].setdefault(
                    trouve.group("article").strip(),
                    (_nombre(trouve.group("avant")),
                     _nombre(trouve.group("mav"))))
                continue
            trouve = RE_RETIREE.match(ligne)
            if trouve:
                trace["retirees"].setdefault(
                    trouve.group("article").strip(),
                    _nombre(trouve.group("nb")))
    return par_lot


def _of_debit_sorti(lot):
    """L'OF de debit existe-t-il deja, actif ou termine ?

    Un ordre ANNULE ne compte pas : il ne consomme plus rien, et le besoin
    matiere redevient modifiable. C'est la meme lecture que _of_debit_actif,
    elargie aux ordres termines — un lot deja fabrique ne se corrige pas
    davantage qu'un lot en cours.
    """
    return lot.production_ids.filtered(
        lambda p: p.lot_production_type == "debit" and p.state != "cancel")[:1]


def _retablir(lot, trace):
    """Remet la base, la quantite et les metres d'avant la reprise.

    Rend la liste des articles retablis, pour la note du fil.
    """
    retablis = []
    for ligne in lot.material_line_ids:
        avant = trace["ajustees"].get(ligne.product_id.display_name)
        if not avant:
            continue
        barres, metres = avant
        if barres <= 0:
            # Une quantite nulle est refusee par la contrainte du besoin
            # matiere, et n'aurait de toute facon aucun sens : on garde ce
            # qui est la et on le signale.
            _logger.warning(
                "Lot %s : %s aurait ete retabli a zero barre, laisse en "
                "place.", lot.display_name, ligne.product_id.display_name)
            continue
        retablis.append((ligne.product_id.display_name,
                         ligne.product_qty, barres))
        ligne.write({
            "product_qty": barres,
            "debit_length": metres,
            "pricer_qty": barres,
            "pricer_debit_length": metres,
        })
    return retablis


def _dire_les_retraits(lot, trace):
    """Nomme les profiles que la reprise avait retires, SANS les recreer.

    Un profile retire des nomenclatures doit rester retire : c'est le seul
    geste de la reprise qui etait juste. On le dit quand meme, pour que le
    metier sache ce qui a quitte le besoin matiere pendant la semaine.
    """
    dits = []
    for nom, barres in sorted(trace["retirees"].items()):
        article = _article_par_nom(lot.env, nom)
        if not article:
            _logger.info(
                "Lot %s : article « %s » retire des nomenclatures, "
                "introuvable aujourd'hui (%s barre(s)).",
                lot.display_name, nom, barres)
        dits.append((nom, barres))
    return dits


def _article_par_nom(env, nom):
    """L'article designe par son display_name exact, ou un recordset vide."""
    for champ in ("default_code", "name"):
        article = env["product.product"].search(
            [(champ, "=", nom)], limit=1)
        if article:
            return article
    # « [CODE] Libelle » : le display_name tel que le message l'a ecrit.
    trouve = re.match(r"^\[(?P<code>[^\]]+)\]\s*(?P<nom>.*)$", nom)
    if trouve:
        return env["product.product"].search(
            [("default_code", "=", trouve.group("code"))], limit=1)
    return env["product.product"].browse()


def _poser_le_repere(lot, depuis_logikal):
    """Pose bom_debit_length_import sur chaque ligne du lot.

    ``depuis_logikal`` : pour un lot retabli, le repere est la mesure de
    LOGIKAL — c'est l'etat dans lequel l'import avait laisse le lot. Mais
    les deux mesures ne tombent jamais exactement juste : si elles sont a
    portee d'arrondi, on prend celle des nomenclatures, sans quoi ces 3 cm
    couteraient une barre de plus a la premiere generation.

    Pour un lot que la reprise n'a pas touche, on fige l'etat du jour : son
    besoin matiere est celui de l'import, et son ecart part de zero.
    """
    if not depuis_logikal:
        lot._figer_repere_nomenclatures()
        return
    besoin, _refus = lot._besoin_des_nomenclatures_debit()
    for ligne in lot.material_line_ids:
        metres = besoin.get(ligne.product_id)
        repere = ligne.pricer_debit_length
        if metres is not None:
            ecart = abs(metres - repere)
            if (ecart < PRES_DE_L_ARRONDI_M
                    and ecart < PRES_DE_L_ARRONDI_RATIO * (metres or 1.0)):
                repere = metres
        ligne.bom_debit_length_import = repere


def _responsable(lot):
    """A qui adresser l'activite « A verifier ».

    Le lot ne porte pas de responsable : son createur est ce qui s'en
    approche le plus — c'est lui qui a importe le fichier. A defaut,
    l'administrateur, pour que la tache ne tombe nulle part.
    """
    createur = lot.create_uid
    if createur and createur.active:
        return createur
    admin = lot.env.ref("base.user_admin", raise_if_not_found=False)
    return admin or lot.env.user


def _a_verifier(lot, trace):
    """Note et activite sur un lot dont l'OF de debit est deja sorti."""
    debit = _of_debit_sorti(lot)
    lignes = []
    for nom, (barres, metres) in sorted(trace["ajustees"].items()):
        ligne = lot.material_line_ids.filtered(
            lambda l: l.product_id.display_name == nom)
        lignes.append(
            "<tr><td>%s</td><td class='text-end'>%s</td>"
            "<td class='text-end'>%s</td></tr>" % (
                nom, barres,
                ligne[:1].product_qty if ligne else "—"))
    for nom, barres in sorted(trace["retirees"].items()):
        lignes.append(
            "<tr><td>%s</td><td class='text-end'>%s</td>"
            "<td class='text-end'>%s</td></tr>" % (
                nom, barres, "retiré"))
    corps = (
        "<b>À vérifier : barres recalculées avant le correctif du 09/12</b>"
        "<br/>Le besoin matière de ce lot a été recalculé entre le 02/12 et "
        "le 09/12/2026 par une règle qui confondait l'arrondi des "
        "nomenclatures avec une modification. Son OF de débit %(of)s est "
        "déjà sorti : <b>rien n'a été corrigé automatiquement</b>, ni ici, "
        "ni sur l'OF, ni sur les achats."
        "<br/>Comparez et complétez à la main si besoin :"
        "<table class='table table-sm'><thead><tr><th>Article</th>"
        "<th class='text-end'>Barres LOGIKAL</th>"
        "<th class='text-end'>Besoin matière aujourd'hui</th>"
        "</tr></thead><tbody>%(lignes)s</tbody></table>"
    ) % {"of": debit.display_name or "—", "lignes": "".join(lignes)}
    lot.message_post(body=corps, subtype_xmlid="mail.mt_note")
    try:
        lot.activity_schedule(
            "mail.mail_activity_data_todo",
            summary="Barres recalculées avant le correctif du 09/12",
            note=corps,
            user_id=_responsable(lot).id)
    except Exception:  # noqa: BLE001 — la note est deja posee, l'essentiel
        _logger.exception(
            "Activite « a verifier » sur le lot %s", lot.display_name)
    return debit


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})

    # 1. UNE BASE POUR TOUTES LES LIGNES. Faute de mieux, la quantite du
    #    jour : pour un lot que personne n'a touche, c'est bien celle de
    #    LOGIKAL. En SQL, il y en a des dizaines de milliers.
    cr.execute("""
        UPDATE fma_lot_material_line
           SET pricer_qty = product_qty,
               pricer_debit_length = COALESCE(debit_length, 0.0)
         WHERE COALESCE(pricer_qty, 0.0) = 0.0
    """)
    _logger.info("Base LOGIKAL posee sur %s ligne(s) de besoin matiere.",
                 cr.rowcount)
    env["fma.lot.material.line"].invalidate_model(
        ["pricer_qty", "pricer_debit_length"])

    # 2. LES LOTS QUE LA REPRISE A TOUCHES, relus dans leur propre fil.
    reprises = _lire_les_reprises(env)
    _logger.info("%s lot(s) portent un rapport de reprise depuis le %s.",
                 len(reprises), DEPUIS[:10])

    retablis, a_verifier = [], []
    for lot, trace in reprises.items():
        try:
            with cr.savepoint():
                if _of_debit_sorti(lot):
                    # 5. ON NE TOUCHE PAS AUX BARRES : l'OF est sorti, les
                    #    achats peuvent etre partis. On nomme, et un humain
                    #    tranche. Le repere, lui, est pose sur l'etat du
                    #    jour : il ne change rien maintenant, et il evite un
                    #    doublement des barres si cet OF venait a etre
                    #    annule.
                    _a_verifier(lot, trace)
                    _poser_le_repere(lot, depuis_logikal=False)
                    a_verifier.append(lot)
                    continue
                detail = _retablir(lot, trace)
                dits = _dire_les_retraits(lot, trace)
                _poser_le_repere(lot, depuis_logikal=True)
                if detail or dits:
                    lot.message_post(
                        body=_note_de_retablissement(detail, dits),
                        subtype_xmlid="mail.mt_note")
                retablis.append(lot)
        except Exception:  # noqa: BLE001 — un lot ne doit pas tout arreter
            _logger.exception(
                "Retablissement du lot %s", lot.display_name)

    # 3. LE REPERE DES AUTRES LOTS : l'etat du jour, pour que l'ecart parte
    #    de zero. Sur TOUS les lots vivants, OF de debit sorti ou non : une
    #    ligne sans repere serait lue plus tard comme un ajout de toute sa
    #    longueur, et un OF de debit peut etre annule.
    autres = env["fma.lot.fabrication"].search([
        ("state", "not in", ("done", "cancel")),
        ("id", "not in", [l.id for l in reprises]),
    ])
    figes = 0
    for rang, lot in enumerate(autres, start=1):
        if not lot.material_line_ids:
            continue
        try:
            with cr.savepoint():
                lot._figer_repere_nomenclatures()
                figes += 1
        except Exception:  # noqa: BLE001
            _logger.exception("Repere du lot %s", lot.display_name)
        if rang % 50 == 0:
            _logger.info("Repere pose : %s / %s lot(s).", rang, len(autres))

    # 4. L'AJUSTEMENT, avec la nouvelle regle, sur les lots retablis.
    recalcules = 0
    for lot in retablis:
        try:
            with cr.savepoint():
                lot._reprendre_nomenclatures_debit()
                recalcules += 1
        except Exception:  # noqa: BLE001
            _logger.exception("Ajustement du lot %s", lot.display_name)

    _logger.info(
        "Barres LOGIKAL : %s lot(s) retablis et reajustes, %s lot(s) a "
        "verifier (OF de debit deja sorti), %s lot(s) sans reprise dont le "
        "repere a ete fige.", recalcules, len(a_verifier), figes)
    if a_verifier:
        _logger.warning(
            "LOTS A VERIFIER A LA MAIN : %s",
            ", ".join(sorted(lot.display_name for lot in a_verifier)))


def _note_de_retablissement(detail, dits):
    """Dit dans le fil ce que la migration a remis en place."""
    corps = ["<b>Barres rétablies au plan de coupe LOGIKAL</b><br/>"
             "Le besoin matière avait été recalculé entre le 02/12 et le "
             "09/12/2026 par une règle qui confondait l'arrondi des "
             "nomenclatures avec une modification. Il repart de LOGIKAL, "
             "et ne bougera plus que de l'écart réel des nomenclatures."]
    if detail:
        corps.append(
            "<table class='table table-sm'><thead><tr><th>Article</th>"
            "<th class='text-end'>Avant</th>"
            "<th class='text-end'>Rétabli à</th></tr></thead><tbody>%s"
            "</tbody></table>" % "".join(
                "<tr><td>%s</td><td class='text-end'>%s</td>"
                "<td class='text-end'><b>%s</b></td></tr>" % (nom, av, ap)
                for nom, av, ap in detail))
    if dits:
        corps.append(
            "<br/>Profilés retirés des nomenclatures pendant cette période, "
            "<b>non rétablis</b> — un profilé retiré doit rester retiré :"
            "<br/>%s" % "<br/>".join(
                "- %s (%s barre(s))" % (nom, nb) for nom, nb in dits))
    return "".join(corps)
