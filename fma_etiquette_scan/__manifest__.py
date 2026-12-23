# -*- coding: utf-8 -*-
{
    "name": "FMA Etiquettes, scan atelier et SAV",
    # 1.0.0 : etiquette par menuiserie (Code128 + QR), poste de scan pour la
    # declaration de fabrication, localisation et SAV au numero de serie.
    # 1.7.0 : ligne Chantier. Les menuiseries sortent en co-produits de
    # l'OF d'assemblage d'affaire : leurs etiquettes se lisent dans
    # fma_series_menuiserie_ids, le scan ouvre cet ordre, et l'etiquette
    # garde la complexite de LA menuiserie, pas celle de l'affaire.
    # 1.8.0 : LIGNE CHANTIER, DEUX ETIQUETTES PAR AFFAIRE — le debit et
    # l'assemblage —, et non une par menuiserie. L'affaire se declare d'un
    # bloc : ses menuiseries n'ont plus ni casier ni numero a elles, et en
    # imprimer autant que l'affaire en compte ne donnait qu'un paquet que
    # personne ne scannait. L'OF d'affaire tombe donc dans le cas general :
    # une etiquette, au numero de l'ordre en Code128, repere « ASSEMBLAGE »
    # et la complexite de TOUTE l'affaire — « A*2 B*1 » —, qui est bien ce
    # que cette etiquette doit dire puisqu'elle est la seule.
    #
    # LE DEBIT SORT PREMIER, ET C'EST DESORMAIS DIT. L'ordre du paquet suit
    # celui de l'atelier. En Diffus, le debit sortait premier par accident :
    # il n'a pas de ligne de lot, donc un rang de 0 quand les assemblages
    # comptent a partir de 10. En Chantier, l'OF d'affaire n'en a pas non
    # plus, et le numero d'ordre tranchait alors — celui du debit est le plus
    # recent des deux, puisque le MTO cree l'assemblage a la confirmation de
    # la commande. L'assemblage sortait premier.
    # 1.8.2 : RETOUR A DEUX ETIQUETTES EN CHANTIER — une de debit, une
    # d'assemblage. La 1.8.1 n'en sortait qu'une, « AFFAIRE », au nom du lot,
    # scannable aux deux postes. Decision de david du 11/12/2026 : l'atelier
    # veut une etiquette par ordre, comme avant. Le code-barres redevient donc
    # le numero de l'ordre, et stock_lot ne cherche plus de lot Chantier.
    # 1.8.4 : un repere accentue garde un CODE-BARRES (le numero de l'ordre),
    # et non plus un QR code que les douchettes 1D ne lisent pas.
    "version": "19.0.1.8.4",
    "category": "Manufacturing",
    "summary": "Une etiquette par menuiserie : declaration de fabrication au "
               "scan, localisation et SAV au numero de serie",
    "description": """
Etiquettes, scan et SAV par menuiserie
======================================

Le lot de fabrication cree un ordre et un numero de serie par menuiserie.
Ce module s'appuie sur ce numero, et sur lui seul :

* une **etiquette** 100 x 150 mm par menuiserie (code-barres Code128 du
  numero de serie, QR code de declaration SAV) ;
* un **poste de scan** — douchette USB ou PDA en mode clavier — pour
  declarer la fabrication menuiserie par menuiserie, localiser une
  menuiserie et ouvrir un ticket SAV ;
* le **SAV au numero de serie** : ticket d'assistance rattache a la
  menuiserie, a son ordre, a son lot et a sa commande.

Voir README.md.
""",
    "author": "FMA",
    "license": "LGPL-3",
    "depends": [
        # Porte le lot, la scission en un ordre par menuiserie et les numeros
        # de serie pre-affectes : tout ce que l'etiquette designe.
        "fma_lot_fabrication",
        "mrp",
        "stock",
        # Lecture d'un code-barres sans que le curseur soit dans un champ.
        "barcodes",
        # Deja tire par « custom ». Ni helpdesk_stock ni helpdesk_repair ne
        # sont installes chez FMA : le lien ticket -> numero de serie est
        # porte ici (fma_serial_id).
        "helpdesk",
    ],
    "data": [
        "security/ir.model.access.csv",
        "data/ir_config_parameter.xml",
        "report/paperformat.xml",
        "report/etiquette_menuiserie.xml",
        "wizard/fma_poste_scan_views.xml",
        "views/stock_lot_views.xml",
        "views/mrp_production_views.xml",
        "views/fma_lot_fabrication_views.xml",
        "views/helpdesk_ticket_views.xml",
        "views/sav_templates.xml",
        "views/menus.xml",
    ],
    "installable": True,
    "application": False,
    "auto_install": False,
}
