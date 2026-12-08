# -*- coding: utf-8 -*-
import logging
import re

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

# Un code affaire commence par A, deux chiffres d'annee, deux de mois, puis un
# compteur : « A24-04-01435 ». C'est le numero du premier devis du chantier —
# c'est ainsi que les affaires sont nommees chez FMA, et on le conserve. Ce
# qui suit dans le nom du projet (« /1 », un separateur, un libelle) n'en fait
# pas partie.
MOTIF_CODE = re.compile(r"^A\d{2}-\d{2}-\d+")

# LA GED CHANTIER : quatre repertoires, les memes sur tous les chantiers.
# Demande du client. Les prefixes A a D ne sont pas decoratifs : Documents
# trie les dossiers par nom, et c'est eux qui fixent l'ordre d'affichage.
# Les noms sont exacts, espace compris dans « B_CDES FRS ».
SOUS_DOSSIERS_GED = ("A_FINANCIER", "B_CDES FRS", "C_PLANS", "D_PROD")

#: Les champs du dossier parent qu'un sous-dossier reprend quand ils
#: existent. Les droits en font partie : un sous-dossier qui ne les reprend
#: pas serait plus ouvert -- ou plus ferme -- que le dossier du chantier.
CHAMPS_HERITES_GED = (
    "company_id", "owner_id", "access_internal", "access_via_link",
)

#: LE JOUR OU LA GED EST ENTREE EN SERVICE, en UTC. 23h00 la veille, parce
#: que create_date est stockee en UTC et que la journee francaise du 8
#: commence a 23h00 le 7 : sans cela, un chantier cree entre minuit et une
#: heure du matin passerait pour ancien.
DATE_GED = "2026-12-07 23:00:00"

#: LE NETTOYAGE RETENU : les chantiers d'AVANT la GED. Ils n'ont jamais eu
#: ces quatre repertoires et personne ne les y attend ; celui qu'on rouvrira
#: les recevra par le bouton Documents, qui les cree a la demande. C'est le
#: domaine par defaut : il ramene la GED a ce qu'elle pesait avant la
#: reprise, donc a un ecran Documents qui s'ouvre.
DOMAINE_GED_ANCIENS = [("create_date", "<", DATE_GED)]

#: Autre critere, mesurable : factures, et plus rien a facturer.
#: C'est-a-dire SOLDES. Lu litteralement, « garder les chantiers non
#: factures » voudrait dire x_montant_facture = 0 et emporterait les
#: chantiers EN COURS de facturation -- une premiere situation payee, le
#: reste a venir --, qui sont precisement ceux ou l'on depose encore des
#: plans. On ne retire donc la GED que de ce qui est fini.
DOMAINE_GED_SOLDE = [
    ("x_montant_facture", ">", 0),
    ("x_reste_a_facturer", "<=", 0),
]

#: La lecture litterale, pour mesure : tout chantier qui porte une facture.
DOMAINE_GED_FACTURE = [("x_montant_facture", ">", 0)]


class ProjectProject(models.Model):
    """Le projet porte le chantier : son code, son chiffrage, son vendu.

    Jusqu'ici le montant chiffre d'une affaire etait porte par un devis a
    0 EUR cree pour l'occasion, faute d'objet ou le mettre. Ce devis fantome
    fausse le nombre de devis, le taux de transformation et l'encours, et son
    montant doit etre corrige a la main a chaque tranche vendue.

    On ne se sert pas du budget natif : il mesure un realise **comptable**
    face a une prevision, alors que le besoin porte sur le **vendu**,
    c'est-a-dire les commandes confirmees. Une commande confirmee non encore
    facturee ne produit aucune ecriture : le budget la verrait a zero.
    Le budget natif garde tout son sens pour le suivi des couts par chantier,
    via l'analytique — c'est un autre sujet.
    """

    _inherit = "project.project"

    # On declare l'inverse de sale.order.project_id plutot que de compter sur
    # un One2many natif : sale_project ne garantit pas son existence d'une
    # version a l'autre. Meme raison pour la devise, prise sur la societe.
    x_commande_ids = fields.One2many(
        "sale.order",
        "project_id",
        string="Commandes du chantier",
    )
    x_currency_id = fields.Many2one(
        "res.currency",
        related="company_id.currency_id",
        string="Devise",
    )

    # Code affaire, sans suffixe de tranche. Historiquement ecrit dans le nom
    # du projet (« A24-04-01435/1 - COULISSANTS COPRO »), donc de facon
    # irreguliere : certains projets portent un suffixe, d'autres non, et il
    # ne designe pas la tranche — un projet en « /1 » peut porter six
    # commandes. On l'isole ici pour fabriquer les references de tranche sans
    # dependre de la facon dont le nom a ete saisi.
    x_code_affaire = fields.Char(
        string="Code affaire",
        index="btree_not_null",
        help="Code de l'affaire, sans suffixe de tranche. Alimente depuis le "
             "nom du projet a la reprise, saisissable ensuite.",
    )

    x_montant_chiffrage = fields.Monetary(
        string="Montant chiffré",
        currency_field="x_currency_id",
        help="Valeur totale estimee du chantier, saisie une seule fois.",
    )

    x_montant_vendu = fields.Monetary(
        string="Montant vendu",
        currency_field="x_currency_id",
        compute="_compute_montants_chantier",
        store=True,
        help="Somme hors taxes des commandes confirmees du chantier.",
    )

    x_reste_a_vendre = fields.Monetary(
        string="Reste à vendre",
        currency_field="x_currency_id",
        compute="_compute_montants_chantier",
        store=True,
    )

    x_montant_facture = fields.Monetary(
        string="Montant facturé",
        currency_field="x_currency_id",
        compute="_compute_montants_chantier",
        store=True,
        help="Somme hors taxes des factures comptabilisees du chantier, "
             "avoirs deduits.",
    )

    x_reste_a_facturer = fields.Monetary(
        string="Reste à facturer",
        currency_field="x_currency_id",
        compute="_compute_montants_chantier",
        store=True,
        help="Vendu moins facture : l'engagement pris envers le client qui "
             "reste a transformer en facture.",
    )

    x_tranche_count = fields.Integer(
        string="Nombre de tranches",
        compute="_compute_montants_chantier",
        store=True,
    )

    @api.model_create_multi
    def create(self, vals_list):
        """Deduit le code affaire du nom quand il n'est pas fourni.

        Le nom d'un chantier commence par le numero de son premier devis :
        « A24-04-01435 - COULISSANTS COPRO ». Plutot que d'exiger une saisie
        de plus, on relit ce numero dans le nom. Un projet cree depuis un
        autre ecran que le devis recoit donc son code sans que personne y
        pense.
        """
        for vals in vals_list:
            if vals.get("x_code_affaire"):
                continue
            nom = vals.get("name")
            # Le nom peut arriver en dictionnaire de traductions.
            if isinstance(nom, dict):
                nom = nom.get("fr_FR") or nom.get("en_US")
            trouve = MOTIF_CODE.match((nom or "").strip())
            if trouve:
                vals["x_code_affaire"] = trouve.group(0)

        projets = super().create(vals_list)

        # Chantier cree depuis un devis : on le rattache tout de suite, sinon
        # il faudrait revenir sur le devis pour le selectionner a la main.
        devis_id = self.env.context.get("fma_devis_a_rattacher")
        if devis_id and len(projets) == 1:
            devis = self.env["sale.order"].browse(devis_id).exists()
            if devis and not devis.project_id:
                # x_studio_bureau_dtude se recalcule depuis project_id.user_id.
                # Sur un devis qui n'en a pas encore, laisser le calcul poser
                # le responsable du chantier est exactement ce qu'on veut ;
                # sur un devis deja renseigne, ce serait un ecrasement.
                avant = devis.x_studio_bureau_dtude
                devis.project_id = projets.id
                if avant and devis.x_studio_bureau_dtude != avant:
                    devis.x_studio_bureau_dtude = avant

        # Le dossier du projet existe deja ici : documents_project le cree
        # dans son propre create, qui s'est execute dans le super ci-dessus.
        projets._fma_creer_dossiers_ged()

        return projets

    def write(self, vals):
        """Rattrape la GED quand le dossier du projet arrive ou change.

        Couvre deux cas : un projet qui recoit son dossier Documents apres
        coup -- un projet ancien qu'on rouvre, un rattrapage lance a la main
        --, et un projet qu'on rebranche sur un autre dossier.

        IL N'Y A PAS DE BOOLEEN « use_documents » EN 19. Le projet ne porte
        que document_count, document_ids et documents_folder_id : « Documents
        est actif sur ce projet » se dit exactement par le fait qu'il a un
        dossier. C'est donc le seul declencheur.
        """
        resultat = super().write(vals)
        if "documents_folder_id" in vals:
            self._fma_creer_dossiers_ged()
        return resultat

    def action_fma_ouvrir_documents(self):
        """Ouvre les documents du chantier, sur son seul dossier.

        Raccourci demande le 08/12/2026 : depuis le devis on ouvre le
        chantier, et il fallait passer par son tableau de bord pour trouver
        les documents. Le bouton se place a cote de Taches et Dashboard.

        ELLE PART DE L'ACTION NATIVE -- action_view_documents_project, de
        documents_project -- et ne fait que RESTREINDRE son domaine. C'est ce
        qui garde l'ecran Documents complet : apercu, glisser-deposer,
        panneau de droite. Le reecrire a la main donnerait une liste
        appauvrie.

        ET C'EST AUSSI CE QUI LA REND RAPIDE. La base porte 78 328 dossiers
        depuis la GED -- quatre par chantier, 15 646 chantiers --, et
        l'ecran Documents en construit l'arbre a chaque ouverture : il
        mettait plusieurs secondes a s'afficher. Ici le domaine se limite au
        dossier du chantier et a ses sous-dossiers, ce que permet le fait que
        documents.document soit hierarchique par folder_id.

        Elle cree le dossier et les quatre repertoires s'ils manquent : c'est
        le rattrapage a la demande des chantiers que la reprise n'a pas
        servis.
        """
        self.ensure_one()
        if not self.documents_folder_id and hasattr(
                self, "_create_missing_folders"):
            self._create_missing_folders()
        self._fma_creer_dossiers_ged()

        dossier = self.documents_folder_id
        if not dossier:
            raise UserError(_(
                "Ce chantier n'a pas de dossier Documents, et il n'a pas pu "
                "en recevoir un. Prévenez l'administrateur : sans dossier, "
                "la GED du chantier n'a nulle part où se ranger."))

        action = self.action_view_documents_project()
        if not isinstance(action, dict):
            return action

        # child_of : le dossier du chantier ET ses quatre sous-dossiers d'un
        # seul domaine, puisque documents.document a folder_id pour parent.
        action["domain"] = [("folder_id", "child_of", dossier.id)]
        # Le contexte d'une action lue en base peut etre une CHAINE a
        # evaluer ; on ne la fusionne pas, on la remplace.
        contexte = action.get("context")
        contexte = dict(contexte) if isinstance(contexte, dict) else {}
        contexte.update({
            "default_folder_id": dossier.id,
            "searchpanel_default_folder_id": dossier.id,
        })
        action["context"] = contexte
        action["name"] = _("Documents — %s", self.display_name)
        return action

    @api.model
    def _fma_nettoyer_ged(self, domaine=None, supprimer=False, paquet=200):
        """Retire les quatre dossiers de GED des chantiers soldes.

        POURQUOI. La reprise du 08/12/2026 a cree quatre dossiers sur les
        15 646 chantiers : la base en porte 78 328, et l'ecran Documents en
        construit l'arbre a chaque ouverture -- plusieurs secondes. Les
        dossiers des chantiers finis ne servent a rien : avant la reprise, la
        GED ne contenait que 152 fichiers.

        ELLE NE SUPPRIME RIEN PAR DEFAUT. ``supprimer=False`` MESURE et
        journalise, sans toucher la base. C'est le mode a passer d'abord : la
        suppression, elle, est irreversible et porte sur des dizaines de
        milliers d'enregistrements.

        TROIS GARDES, ET AUCUNE N'EST FACULTATIVE :

        * seul un dossier dont le nom est l'un des quatre de SOUS_DOSSIERS_GED
          est candidat. Un dossier cree a la main par quelqu'un ne l'est pas ;
        * il doit etre RANGE DIRECTEMENT sous le dossier du chantier. Un
          dossier homonyme ailleurs dans la GED n'est pas touche ;
        * il doit etre VIDE -- aucun document, aucun sous-dossier, archives
          compris. Un dossier qui contient quoi que ce soit est epargne et
          compte a part.

        Le chantier garde son propre dossier : c'est documents_project qui le
        pose, et le retirer casserait le bouton Documents. Et si quelqu'un
        rouvre un chantier solde, le bouton recree ses quatre repertoires a
        la demande.

        PAR DEFAUT, LES CHANTIERS D'AVANT LA GED (DOMAINE_GED_ANCIENS).
        Ils n'ont jamais eu ces quatre repertoires, et celui qu'on rouvrira
        les recevra par le bouton Documents. DOMAINE_GED_SOLDE et
        DOMAINE_GED_FACTURE restent disponibles pour mesurer d'autres
        decoupes.

        Rend un rapport : {'chantiers', 'vides', 'gardes', 'supprimes'}.
        """
        Document = self.env["documents.document"].sudo().with_context(
            active_test=False)
        chantiers = self.with_context(active_test=False).search(
            domaine if domaine is not None else DOMAINE_GED_ANCIENS)

        rapport = {
            "chantiers": len(chantiers),
            "vides": 0,
            "gardes": 0,
            "supprimes": 0,
        }
        _logger.info(
            "Nettoyage GED : %s chantier(s) retenus, suppression=%s",
            len(chantiers), supprimer)

        for debut in range(0, len(chantiers), paquet):
            a_vider = Document.browse()
            for chantier in chantiers[debut:debut + paquet]:
                dossier = chantier.documents_folder_id
                if not dossier:
                    continue
                candidats = Document.search([
                    ("folder_id", "=", dossier.id),
                    ("type", "=", "folder"),
                    ("name", "in", list(SOUS_DOSSIERS_GED)),
                ])
                for candidat in candidats:
                    if Document.search_count([("folder_id", "=", candidat.id)]):
                        rapport["gardes"] += 1
                        continue
                    a_vider |= candidat

            rapport["vides"] += len(a_vider)
            if supprimer and a_vider:
                nombre = len(a_vider)
                a_vider.unlink()
                rapport["supprimes"] += nombre
            self.env.flush_all()
            self.env.invalidate_all()

        _logger.info(
            "Nettoyage GED : %s dossier(s) vides, %s gardes car non vides, "
            "%s supprimes", rapport["vides"], rapport["gardes"],
            rapport["supprimes"])
        return rapport

    def _fma_creer_dossiers_ged(self):
        """Cree les quatre dossiers de la GED sous le dossier du chantier.

        Le client veut les memes quatre repertoires sur tous les chantiers --
        A_FINANCIER, B_CDES FRS, C_PLANS, D_PROD -- sans avoir a les creer a
        la main. Ils sont ranges sous le dossier que documents_project donne
        deja a chaque projet.

        IDEMPOTENTE : elle ne cree que ce qui manque, et elle ne supprime, ne
        renomme ni ne deplace jamais rien -- aucun document n'est touche. On
        peut donc l'appeler autant de fois qu'on veut, et c'est ce qui permet
        a la migration de rattraper les chantiers existants.

        UN SOUS-DOSSIER RENOMME A LA MAIN SERA RECREE SOUS SON NOM D'ORIGINE.
        C'est voulu : la GED vaut par le fait que les quatre repertoires
        s'appellent partout pareil. Le dossier renomme n'est pas touche, il
        reste a cote avec son contenu.

        Rend les dossiers crees.
        """
        Document = self.env["documents.document"].sudo().with_context(
            active_test=False)
        champs = Document._fields
        herites = [c for c in CHAMPS_HERITES_GED if c in champs]
        a_creer = []
        for projet in self:
            parent = projet.documents_folder_id
            if not parent:
                continue
            deja = set(Document.search([
                ("folder_id", "=", parent.id),
                ("type", "=", "folder"),
                ("name", "in", list(SOUS_DOSSIERS_GED)),
            ]).mapped("name"))
            for nom in SOUS_DOSSIERS_GED:
                if nom in deja:
                    continue
                valeurs = {
                    "name": nom,
                    "type": "folder",
                    "folder_id": parent.id,
                }
                for champ in herites:
                    valeur = parent[champ]
                    # Un Many2one rend un enregistrement, pas un identifiant.
                    if champs[champ].type == "many2one":
                        valeur = valeur.id
                    valeurs[champ] = valeur
                # PAS DE res_model NI DE res_id SUR UN SOUS-DOSSIER.
                # Les rattacher au chantier les ferait entrer dans son
                # document_ids, donc dans le compteur « Documents » : un
                # chantier sans le moindre fichier afficherait 4. Le bouton
                # Documents du projet n'en a pas besoin — il ouvre le
                # DOSSIER du chantier, et les sous-dossiers y sont par leur
                # folder_id. Decision david du 08/12/2026.
                a_creer.append(valeurs)

        if not a_creer:
            return Document.browse()
        return Document.create(a_creer)

    # Le chemin vers les factures passe par order_line.invoice_lines.move_id
    # et non par sale.order.invoice_ids. Ce dernier est un champ CALCULE et
    # NON STOCKE : Odoo ne peut pas en faire un declencheur fiable, et le
    # montant facture serait reste fige apres comptabilisation d'une facture.
    # Le chemin retenu ne traverse que des champs stockes — la table de
    # liaison sale_order_line_invoice_rel, puis move_id et son etat — donc le
    # recalcul se declenche a coup sur.
    @api.depends(
        "x_commande_ids.state",
        "x_commande_ids.amount_untaxed",
        "x_commande_ids.order_line.invoice_lines.move_id.state",
        "x_commande_ids.order_line.invoice_lines.move_id.move_type",
        "x_commande_ids.order_line.invoice_lines.move_id.amount_untaxed",
        "x_montant_chiffrage",
    )
    def _compute_montants_chantier(self):
        for projet in self:
            commandes = projet.x_commande_ids
            # « validated » est un etat propre a FMA, entre le devis envoye et
            # la commande : le client a valide, la vente est acquise meme si
            # la confirmation administrative n'a pas encore eu lieu. Il compte
            # donc dans le vendu, au meme titre que « sale » et « done ».
            # L'ignorer sous-estimerait le portefeuille de tout ce qui est
            # gagne mais pas encore transforme en commande.
            vendues = commandes.filtered(
                lambda o: o.state in ("validated", "sale", "done")
            )
            projet.x_montant_vendu = sum(vendues.mapped("amount_untaxed"))

            # Sans chiffrage, « reste a vendre » n'a pas de sens : la
            # soustraction donnerait le vendu en negatif, et ce nombre
            # remonterait tel quel dans les totaux et dans Power BI. On le
            # laisse a zero tant que le montant chiffre n'est pas saisi.
            projet.x_reste_a_vendre = (
                projet.x_montant_chiffrage - projet.x_montant_vendu
                if projet.x_montant_chiffrage
                else 0.0
            )

            # mapped dedoublonne : une facture qui couvre deux commandes du
            # meme chantier n'est comptee qu'une fois. Les avoirs se
            # soustraient, sinon un geste commercial gonflerait le facture.
            # Seules les factures comptabilisees comptent : un brouillon
            # n'engage rien.
            factures = commandes.mapped("invoice_ids").filtered(
                lambda m: m.state == "posted"
            )
            projet.x_montant_facture = sum(
                m.amount_untaxed * (-1 if m.move_type == "out_refund" else 1)
                for m in factures
            )
            projet.x_reste_a_facturer = (
                projet.x_montant_vendu - projet.x_montant_facture
            )

            # Toutes les commandes comptent comme tranches, pas seulement les
            # confirmees : un devis en cours de negociation est une tranche, et
            # il doit deja porter son rang.
            projet.x_tranche_count = len(commandes)
