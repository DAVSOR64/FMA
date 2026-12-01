# -*- coding: utf-8 -*-
"""Structure du format pivot, commune a tous les pricers.

Le pivot est volontairement du Python nu (dataclasses) : il doit pouvoir etre
construit et controle sans base Odoo, dans un simple script.

Unites normalisees :

* longueurs en **millimetres** (les pricers melangent m et mm) ;
* quantites de composants **par exemplaire de menuiserie**, jamais cumulees ;
* quantites de barres **par lot**, cumulees, telles que le pricer les a
  optimisees.
"""
from dataclasses import dataclass, field


@dataclass
class Component:
    """Article ou vitrage consomme par une menuiserie, pour un exemplaire."""

    kind: str  # "article" | "glass"
    code: str
    #: Reference COMPLETE telle que le fichier la porte (``ArticleCode``),
    #: prefixe fournisseur compris : « FMA JEU DE CLES », « TEC T720060 ».
    #: Le connecteur la reprend telle quelle pour les fournisseurs qu'il ne
    #: traite pas specialement ; ``code`` seul ne suffit alors pas a retrouver
    #: l'article.
    ref_fichier: str = ""
    #: ``ArticleCode_BaseNumber`` : le code SANS suffixe de teinte. C'est
    #: de lui que sqlite_connector derive la reference LOGIKAL qu'il
    #: stocke, en la prefixant selon le fournisseur. Sans ce champ, on ne
    #: pouvait pas reconstituer la cle de recherche.
    base_code: str = ""
    #: ``ArticleCode_Supplier`` : le fournisseur tel que le CODE le porte
    #: (« WICONA »), et non le libelle de la table Suppliers (« WICONA
    #: FRANCE »). C'est lui que sqlite_connector lit pour construire la
    #: reference, donc lui qui fait foi. Vide quand le fichier ne le
    #: donne pas — les barres, notamment.
    code_supplier: str = ""
    description: str = ""
    qty: float = 0.0
    uom: str = ""
    supplier: str = ""
    #: Teinte, telle que le connecteur la porte dans ``x_studio_color_logikal``.
    #: Une meme reference en deux teintes = deux articles Odoo distincts.
    color: str = ""
    price: float = 0.0
    width_mm: float = 0.0
    height_mm: float = 0.0
    #: Longueur d'UNE piece, en millimetres, quand LOGIKAL decoupe cet
    #: article comme une barre : plaque d'isolation, insert coupe-feu, joint
    #: livre en longueur. Le besoin s'ecrit alors en LONGUEUR — qty fois
    #: length_mm — et non en nombre de pieces. Zero pour un article
    #: ordinaire, compte a la piece.
    length_mm: float = 0.0
    #: ``Glass.Info2``, texte libre ou le deviseur ecrit CHARIOT ou PALETTE.
    #: Conserve BRUT : c'est destination_vitrage() qui l'interprete, et lui
    #: seul connait les ecritures reellement rencontrees (« SUR CHARIOT »,
    #: « Chevalet bois »...). Vide pour les articles, qui n'ont pas de
    #: destination — seul le remplissage en a une.
    info_livraison: str = ""


@dataclass
class Cut:
    """Coupe de profile necessaire a un exemplaire de menuiserie."""

    code: str
    #: Reference COMPLETE telle que le fichier la porte (``ArticleCode``),
    #: prefixe fournisseur compris : « FMA JEU DE CLES », « TEC T720060 ».
    #: Le connecteur la reprend telle quelle pour les fournisseurs qu'il ne
    #: traite pas specialement ; ``code`` seul ne suffit alors pas a retrouver
    #: l'article.
    ref_fichier: str = ""
    #: ``ArticleCode_BaseNumber`` — cf. Component.base_code.
    base_code: str = ""
    #: ``ArticleCode_Supplier`` : le fournisseur tel que le CODE le porte
    #: (« WICONA »), et non le libelle de la table Suppliers (« WICONA
    #: FRANCE »). C'est lui que sqlite_connector lit pour construire la
    #: reference, donc lui qui fait foi. Vide quand le fichier ne le
    #: donne pas — les barres, notamment.
    code_supplier: str = ""
    description: str = ""
    supplier: str = ""
    color: str = ""
    length_mm: float = 0.0
    qty: float = 0.0

    @property
    def total_mm(self):
        return self.length_mm * self.qty


@dataclass
class Operation:
    """Temps de main d'oeuvre d'une menuiserie, pour un exemplaire."""

    name: str
    minutes: float = 0.0
    sequence: int = 10


@dataclass
class Menuiserie:
    """Une ligne d'etude du pricer = une ligne de devis Odoo."""

    ref: str
    description: str = ""
    #: Position independante du lot : LOGIKAL suffixe « A » en « A_1 » dans le
    #: lot 1, « A_2 » dans le lot 2. C'est la position de base qui identifie
    #: l'article fabrique, d'un export a l'autre.
    position: str = ""
    qty: float = 1.0  # nombre d'exemplaires identiques
    width_mm: float = 0.0
    height_mm: float = 0.0
    price: float = 0.0
    components: list = field(default_factory=list)  # [Component]
    debit: list = field(default_factory=list)  # [Cut], pour UN exemplaire
    operations: list = field(default_factory=list)  # [Operation], pour UN exemplaire

    @property
    def debit_mm(self):
        """Longueur de profile consommee par un exemplaire."""
        return sum(c.total_mm for c in self.debit)

    def signature(self):
        """Empreinte de ce qui est *fabrique*, independamment du lot.

        Deux positions de lots differents qui produisent la meme empreinte sont
        le meme produit : meme article fabrique, meme nomenclature, donc **une
        seule ligne de devis** — le decoupage en lots n'est qu'un quantitatif
        de production.

        L'empreinte retient le REPERE DE BASE et la definition technique :
        designation, dimensions, composants et debit. Le repere du pricer
        (``A_1``, ``A_2``...) n'y entre pas tel quel — il change d'un lot a
        l'autre pour une menuiserie identique — mais ``position``, dont le
        suffixe de lot a deja ete retire, si.

        SANS LE REPERE, deux positions DISTINCTES techniquement identiques
        fusionnaient. Sur A26-10-10091, les reperes 001 et 007 — la meme porte
        posee a deux endroits du chantier, 8 exemplaires chacun — ne faisaient
        qu'une empreinte : les 16 etaient recales sur la ligne du 001, pendant
        que celle du 007 restait a 8, hors du recalcul puisqu'il n'y a qu'une
        entree par empreinte. Le devis annoncait 24 menuiseries pour 16, et le
        lot ne lancait la fabrication que sous le repere 001.
        """
        if not self.is_manufactured:
            # Position de texte, remise, transport, eco-contribution : rien
            # n'est fabrique, donc rien a mutualiser. Le repere seul fait foi,
            # sans quoi deux lignes de frais differentes fusionneraient.
            return ("!", self.ref.strip())
        comps = sorted(
            (c.kind, c.code, c.color, round(c.qty, 4),
             round(c.width_mm), round(c.height_mm))
            for c in self.components
        )
        cuts = sorted(
            (c.code, c.color, round(c.length_mm, 1), round(c.qty, 4))
            for c in self.debit
        )
        return (
            # Le repere de base : « 001_1 » et « 001_2 » valent « 001 » et
            # restent une seule ligne, « 001 » et « 007 » en font deux.
            (self.position or self.ref).strip(),
            self.description.strip(),
            round(self.width_mm),
            round(self.height_mm),
            tuple(comps),
            tuple(cuts),
        )

    @property
    def is_manufactured(self):
        """Vrai si la position produit quelque chose (nomenclature non vide)."""
        return bool(self.components or self.debit)


@dataclass
class Bar:
    """Barre physique achetee, telle qu'optimisee par le pricer pour ce lot."""

    code: str
    #: Reference COMPLETE telle que le fichier la porte (``ArticleCode``) :
    #: « IDA CI60402 ». ProfileBars la porte, et on ne la lisait pas — la
    #: barre cherchait alors « CI60402.AS » quand l'article s'appelle
    #: « IDA CI60402.AS », et se declarait introuvable alors qu'il existait.
    ref_fichier: str = ""
    #: ``ArticleCode_BaseNumber`` — cf. Component.base_code.
    base_code: str = ""
    #: ``ArticleCode_Supplier`` : le fournisseur tel que le CODE le porte
    #: (« WICONA »), et non le libelle de la table Suppliers (« WICONA
    #: FRANCE »). C'est lui que sqlite_connector lit pour construire la
    #: reference, donc lui qui fait foi.
    code_supplier: str = ""
    description: str = ""
    supplier: str = ""
    color: str = ""
    length_mm: float = 0.0
    qty: float = 1.0
    used_mm: float = 0.0

    @property
    def loss_mm(self):
        return (self.length_mm - self.used_mm) * self.qty


@dataclass
class Lot:
    """Lot de fabrication : le perimetre insecable de l'optimisation de debit."""

    ref: str
    guid: str = ""
    menuiseries: list = field(default_factory=list)  # [Menuiserie]
    bars: list = field(default_factory=list)  # [Bar]

    @property
    def debit_mm(self):
        """Besoin reel du lot, tous exemplaires confondus."""
        return sum(m.debit_mm * m.qty for m in self.menuiseries)

    @property
    def bars_mm(self):
        return sum(b.length_mm * b.qty for b in self.bars)

    @property
    def bar_count(self):
        return sum(b.qty for b in self.bars)


@dataclass
class OrderLine:
    """Ligne d'une commande fournisseur, telle que le pricer l'a optimisee.

    Distincte de :class:`Component` et de :class:`Bar`, qui decrivent un
    BESOIN par menuiserie ou par lot. Celle-ci decrit un ACHAT : elle porte le
    conditionnement, et c'est tout son interet — on n'achete pas 40 pieces
    mais un sachet de 50.
    """

    kind: str  # "piece" | "bar" | "glass"
    code: str
    art_num: str = ""
    description: str = ""
    color: str = ""
    supplier: str = ""
    #: Besoin calcule par le pricer, avant arrondi au conditionnement.
    qty_needed: float = 0.0
    #: Quantite reellement commandee, conditionnement compris.
    qty_ordered: float = 0.0
    #: Taille d'un conditionnement, et nombre de conditionnements. Pour une
    #: barre, ``pack_qty`` est la longueur de la barre en millimetres.
    pack_qty: float = 0.0
    pack_count: float = 0.0
    unit_price: float = 0.0
    total_price: float = 0.0
    currency: str = ""

    @property
    def surplus(self):
        """Ce qui est achete au-dela du besoin, du fait du conditionnement."""
        return max(self.qty_ordered - self.qty_needed, 0.0)


@dataclass
class Purchase:
    """Commande passee a un fournisseur pour une affaire.

    Un pricer peut livrer cette information sans livrer de menuiserie : c'est
    le cas de l'export de commande TechDesign, qui ne porte ni position ni
    coupe. Une commande se rattache donc a une affaire et a des lots, jamais a
    une menuiserie.
    """

    supplier: str = ""
    ref: str = ""
    description: str = ""
    #: Affaire d'origine, telle que le pricer la nomme.
    affaire: str = ""
    #: Lots couverts par la commande. Vide = toute l'affaire.
    lots: list = field(default_factory=list)
    lines: list = field(default_factory=list)  # [OrderLine]
    currency: str = ""

    @property
    def total(self):
        return sum(l.total_price for l in self.lines)


@dataclass
class Quotation:
    """Resultat d'un import : un chiffrage, un ou plusieurs lots."""

    pricer: str
    source: str = ""
    project: dict = field(default_factory=dict)
    lots: list = field(default_factory=list)  # [Lot]
    #: Commandes fournisseur livrees par le pricer, quand il en livre. Vide
    #: pour un export de chiffrage : le besoin d'achat s'y deduit des barres.
    purchases: list = field(default_factory=list)  # [Purchase]
    warnings: list = field(default_factory=list)
    #: Site qui a chiffre — « FMA » ou « F2M ». Il departage les postes de
    #: charge homonymes des deux ateliers (« Debit FMA » / « Debit F2M »).
    site: str = ""
    #: Site de production de l'affaire — « LRE », « CBM », « REM », ou vide.
    #: Lu dans la meme variable que la ligne. A NE PAS CONFONDRE avec
    #: ``site`` ci-dessus, qui vaut « FMA » ou « F2M » et ne sert qu'a
    #: departager les postes de charge homonymes des deux ateliers.
    site_production: str = ""
    #: Ligne de production de l'affaire — « chantier », « diffus », ou vide.
    #: Lue dans UserInteger2, la meme variable que le site de fabrication :
    #: 0/1/2 pour les trois sites en Chantier, 3/4/5 pour les memes en
    #: Diffus. Vide quand le fichier ne la porte pas, et un vide ne s'ecrit
    #: jamais sur la commande. TechDesign ne connait pas cette notion.
    ligne: str = ""
    #: Vrai si l'optimisation de debit est attribuable lot par lot. Faux quand
    #: une barre porte des coupes de plusieurs lots : les barres du fichier ne
    #: sont alors exploitables ni en achat ni en production.
    bars_per_lot: bool = True
    #: Barres dont les coupes relevent de PLUSIEURS lots (phases). Elles ne
    #: sont rattachees a aucun lot : en Diffus, le fichier est alors refuse
    #: (``bars_per_lot`` faux). Une affaire CHANTIER, elle, reunit toutes ses
    #: phases en un seul lot : ces barres y redeviennent exploitables, et
    #: c'est la que le moteur les reprend (cf. pivot/fusion.py).
    bars_partagees: list = field(default_factory=list)  # [Bar]
    #: Conditionnement d'achat par reference, en millimetres : ce qu'UNE unite
    #: d'achat contient de longueur. « PUSize » dans le fichier.
    #:
    #: CE N'EST PAS UNE LONGUEUR DE BARRE, et il ne faut surtout pas le lire
    #: comme telle : mesure faite sur A26-11-10280, les neuf profiles ordinaires
    #: y portent PUSize = 1 m — ils se vendent au metre — alors que leurs barres
    #: font 6,50 m. Diviser un besoin par ce chiffre donnerait quarante-six
    #: « barres » la ou il en faut sept.
    #:
    #: Il vaut en revanche exactement ce qu'il faut pour les articles vendus en
    #: longueur fixe : le tube « Lg 2.5ml » y porte PUSize = 2,5 m, et LOGIKAL
    #: ne lui fait AUCUN plan de coupe (IsSpecialLength = 1, zero ligne dans
    #: ProfileBars). Sans cette valeur, son besoin de debit n'est exprimable
    #: dans aucune unite.
    conditionnements: dict = field(default_factory=dict)
    #: Unite de mesure declaree par le fichier, par reference : « m » ou
    #: « pce ». AllProfiles la donne pour les profiles (« m », sans exception
    #: sur les exports releves), AllArticles pour tout le reste. C'est elle qui
    #: dit si un article se compte en pieces ou en longueur — information que
    #: le moteur deduisait jusqu'ici du fait que LOGIKAL l'avait decoupe.
    unites: dict = field(default_factory=dict)
    #: Longueur d'UNE piece d'article, par reference, en mm — la conversion
    #: piece <-> metre, que rien ne donnait jusqu'ici. AllArticles.Length :
    #: 1,2 m pour la plaque d'isolation « 12x26x1200 mm » de A25-10-09731,
    #: dont LOGIKAL compte le besoin en metres (4,592) alors qu'Odoo la tient
    #: en pieces. Sans elle, ces articles-la bloquaient l'import.
    longueurs_unitaires: dict = field(default_factory=dict)

    @property
    def debit_mm(self):
        return sum(lot.debit_mm for lot in self.lots)

    @property
    def bar_count(self):
        return sum(lot.bar_count for lot in self.lots)

    def merge(self, other):
        """Ajoute un second chiffrage a celui-ci, lot par lot.

        C'est le scenario nominal : un export par lot, deposes l'un apres
        l'autre sur le meme devis. Un lot deja present est **remplace** — on
        reimporte un lot corrige sans toucher aux autres.
        """
        by_ref = {lot.ref: i for i, lot in enumerate(self.lots)}
        for lot in other.lots:
            if lot.ref in by_ref:
                self.lots[by_ref[lot.ref]] = lot
            else:
                by_ref[lot.ref] = len(self.lots)
                self.lots.append(lot)
        # Une commande deja presente est remplacee, comme un lot : on redepose
        # une commande corrigee sans perdre les autres. La reference du
        # fournisseur fait foi, deux fournisseurs pouvant numeroter pareil.
        by_cmd = {(p.supplier, p.ref): i for i, p in enumerate(self.purchases)}
        for achat in other.purchases:
            cle = (achat.supplier, achat.ref)
            if cle in by_cmd:
                self.purchases[by_cmd[cle]] = achat
            else:
                by_cmd[cle] = len(self.purchases)
                self.purchases.append(achat)
        self.warnings.extend(other.warnings)
        self.bars_per_lot = self.bars_per_lot and other.bars_per_lot
        self.bars_partagees.extend(other.bars_partagees or [])
        # Les conditionnements sont une propriete de l'ARTICLE, pas du lot :
        # ils se cumulent sans se remplacer, et un second fichier complete ce
        # que le premier ne portait pas.
        self.conditionnements.update(other.conditionnements or {})
        self.unites.update(other.unites or {})
        self.longueurs_unitaires.update(other.longueurs_unitaires or {})
        return self

    def sale_lines(self):
        """Regroupe les menuiseries en lignes de devis.

        Une ligne commerciale par produit fabrique, quel que soit le nombre de
        lots qui la fabriquent : c'est la vue client. Chaque ligne conserve sa
        repartition par lot, qui alimente ``fma.lot.fabrication.line`` et donc
        la production.

        Renvoie une liste de :class:`SaleLine`, dans l'ordre d'apparition.
        """
        lines = {}
        for lot in self.lots:
            for men in lot.menuiseries:
                key = men.signature()
                line = lines.get(key)
                if line is None:
                    line = lines[key] = SaleLine(
                        ref=men.ref, description=men.description, menuiserie=men
                    )
                elif men.ref not in line.refs:
                    line.refs.append(men.ref)
                line.qty += men.qty
                line.qty_by_lot[lot.ref] = line.qty_by_lot.get(lot.ref, 0.0) + men.qty
        return list(lines.values())


@dataclass
class SaleLine:
    """Une ligne de devis : un produit fabrique, reparti sur un ou plusieurs lots."""

    ref: str
    description: str = ""
    qty: float = 0.0
    #: Quantite a fabriquer par lot : ``{"LOT 1": 10.0, "LOT 2": 10.0, ...}``
    qty_by_lot: dict = field(default_factory=dict)
    #: Reperes du pricer regroupes sous cette ligne (``A_1``, ``A_2``...).
    refs: list = field(default_factory=list)
    #: Une des menuiseries du groupe : elles sont techniquement identiques,
    #: c'est elle qui porte la nomenclature et le debit unitaire.
    menuiserie: object = None

    def __post_init__(self):
        if not self.refs:
            self.refs = [self.ref]
