# -*- coding: utf-8 -*-
"""GED par projet : les quatre dossiers, a chaque chantier.

CE QUE CES TESTS GARDENT. Le client veut trouver les memes quatre
repertoires sur tous ses chantiers. Trois facons de les perdre, et les trois
sont eprouvees ici :

* ne pas les creer a l'ouverture d'un chantier ;
* les creer DEUX fois -- la methode tourne a chaque create et a chaque write
  qui touche le dossier, un doublon ferait quatre dossiers de plus a chaque
  passage ;
* ne pas savoir les recreer, ce qui rendrait la reprise des 15 646 chantiers
  deja en base dependante d'un etat de depart parfait.
"""
from odoo.tests import TransactionCase, tagged

from odoo.addons.fma_sale_order_custom.models.project_project import (
    SOUS_DOSSIERS_GED,
)


@tagged("post_install", "-at_install")
class TestGedProjet(TransactionCase):

    def _dossier_projet(self, projet):
        """Le dossier Documents du chantier, cree au besoin.

        documents_project le pose dans son propre create ; sur une base ou
        ce ne serait pas le cas, on le demande explicitement plutot que de
        faire echouer le test sur une mise en scene.
        """
        if not projet.documents_folder_id and hasattr(
                projet, "_create_missing_folders"):
            projet._create_missing_folders()
        return projet.documents_folder_id

    def _sous_dossiers(self, projet):
        return self.env["documents.document"].sudo().with_context(
            active_test=False).search([
                ("folder_id", "=", projet.documents_folder_id.id),
                ("type", "=", "folder"),
            ])

    def setUp(self):
        super().setUp()
        self.projet = self.env["project.project"].create(
            {"name": "A26-12-99999 - CHANTIER TEST GED"})
        self.dossier = self._dossier_projet(self.projet)
        if not self.dossier:
            self.skipTest(
                "documents_project ne donne pas de dossier au projet sur "
                "cette base : la GED n'a nulle part ou se ranger")
        # Le dossier a pu arriver apres le create, donc apres le passage de
        # _fma_creer_dossiers_ged.
        self.projet._fma_creer_dossiers_ged()

    def test_un_chantier_a_ses_quatre_dossiers(self):
        noms = set(self._sous_dossiers(self.projet).mapped("name"))
        self.assertEqual(
            noms, set(SOUS_DOSSIERS_GED),
            "les quatre repertoires de la GED doivent etre la, et eux seuls")

    def test_rappeler_la_methode_ne_fait_pas_de_doublon(self):
        avant = len(self._sous_dossiers(self.projet))
        self.projet._fma_creer_dossiers_ged()
        self.projet._fma_creer_dossiers_ged()
        self.assertEqual(
            len(self._sous_dossiers(self.projet)), avant,
            "la methode tourne a chaque create et a chaque write : non "
            "idempotente, elle empilerait quatre dossiers par passage")

    def test_un_dossier_supprime_est_recree(self):
        cible = self._sous_dossiers(self.projet).filtered(
            lambda d: d.name == "C_PLANS")
        self.assertTrue(cible, "C_PLANS doit exister avant d'etre supprime")
        cible.sudo().unlink()
        self.assertNotIn(
            "C_PLANS", self._sous_dossiers(self.projet).mapped("name"))

        self.projet._fma_creer_dossiers_ged()
        self.assertIn(
            "C_PLANS", self._sous_dossiers(self.projet).mapped("name"),
            "sans recreation, la reprise des chantiers existants dependrait "
            "d'un etat de depart parfait")

    def test_les_sous_dossiers_reprennent_les_droits_du_parent(self):
        """Un sous-dossier plus ouvert que le chantier serait une fuite."""
        champs = self.env["documents.document"]._fields
        if "access_internal" not in champs:
            self.skipTest("pas de droits d'acces sur documents.document")
        for dossier in self._sous_dossiers(self.projet):
            self.assertEqual(
                dossier.access_internal, self.dossier.access_internal,
                "%s ne reprend pas les droits du dossier du chantier"
                % dossier.name)

    def test_les_sous_dossiers_ne_comptent_pas_comme_documents(self):
        """Un chantier sans fichier ne doit pas afficher « 4 Documents ».

        Les rattacher au projet par res_model/res_id les ferait entrer dans
        son document_ids. Le bouton Documents n'en a pas besoin : il ouvre le
        dossier du chantier, ou ils sont par leur folder_id.
        """
        for dossier in self._sous_dossiers(self.projet):
            self.assertFalse(
                dossier.res_id,
                "%s est rattache au chantier : il comptera comme un document"
                % dossier.name)

    def test_le_dossier_arrive_apres_coup_declenche_la_ged(self):
        """Un chantier qu'on rebranche sur un autre dossier."""
        autre = self.env["documents.document"].sudo().create({
            "name": "Dossier chantier bis",
            "type": "folder",
            "folder_id": self.dossier.folder_id.id or False,
        })
        self.projet.write({"documents_folder_id": autre.id})
        noms = set(self._sous_dossiers(self.projet).mapped("name"))
        self.assertEqual(
            noms, set(SOUS_DOSSIERS_GED),
            "write doit rattraper la GED quand le dossier change")


@tagged("post_install", "-at_install")
class TestNettoyageGed(TransactionCase):
    """Le nettoyage des chantiers soldes : ce qu'il n'a pas le droit de faire.

    Il porte sur des dizaines de milliers d'enregistrements d'un seul appel,
    et la suppression est irreversible. Les quatre tests ci-dessous gardent
    les trois garde-fous et le mode mesure.
    """

    def setUp(self):
        super().setUp()
        self.projet = self.env["project.project"].create(
            {"name": "A20-01-00001 - CHANTIER SOLDE TEST"})
        if not self.projet.documents_folder_id and hasattr(
                self.projet, "_create_missing_folders"):
            self.projet._create_missing_folders()
        if not self.projet.documents_folder_id:
            self.skipTest("pas de dossier Documents sur cette base")
        self.projet._fma_creer_dossiers_ged()
        self.dossier = self.projet.documents_folder_id
        self.Document = self.env["documents.document"].sudo().with_context(
            active_test=False)
        self.domaine = [("id", "=", self.projet.id)]

    def _sous_dossiers(self):
        return self.Document.search([
            ("folder_id", "=", self.dossier.id),
            ("type", "=", "folder"),
        ])

    def test_la_mesure_ne_supprime_rien(self):
        avant = len(self._sous_dossiers())
        rapport = self.env["project.project"]._fma_nettoyer_ged(
            domaine=self.domaine)
        self.assertEqual(
            len(self._sous_dossiers()), avant,
            "le mode par defaut MESURE : il ne doit toucher a rien")
        self.assertEqual(rapport["supprimes"], 0)
        self.assertEqual(rapport["vides"], 4)

    def test_un_dossier_qui_contient_quelque_chose_est_epargne(self):
        plans = self._sous_dossiers().filtered(lambda d: d.name == "C_PLANS")
        self.Document.create({
            "name": "plan-test.txt",
            "type": "binary",
            "folder_id": plans.id,
            "raw": b"plan",
        })

        rapport = self.env["project.project"]._fma_nettoyer_ged(
            domaine=self.domaine, supprimer=True)
        self.assertTrue(
            plans.exists(),
            "un dossier qui contient un fichier ne se supprime pas")
        self.assertEqual(rapport["gardes"], 1)
        self.assertEqual(rapport["supprimes"], 3)

    def test_un_dossier_etranger_a_la_ged_nest_pas_touche(self):
        autre = self.Document.create({
            "name": "E_DIVERS",
            "type": "folder",
            "folder_id": self.dossier.id,
        })
        self.env["project.project"]._fma_nettoyer_ged(
            domaine=self.domaine, supprimer=True)
        self.assertTrue(
            autre.exists(),
            "seuls les quatre dossiers de la GED sont candidats")

    def test_le_dossier_du_chantier_survit(self):
        self.env["project.project"]._fma_nettoyer_ged(
            domaine=self.domaine, supprimer=True)
        self.assertTrue(
            self.dossier.exists(),
            "le retirer casserait le bouton Documents du chantier")
        self.assertEqual(
            self.projet.documents_folder_id, self.dossier)
