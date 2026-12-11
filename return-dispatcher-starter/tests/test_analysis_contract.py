import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from ai_client import AIClientError, prepare_analysis_context
from analysis_contract import assemble_full_response
from app import _load_analysis_context
from database import DATA_DIR, connect_database, import_initial_data


class AnalysisContractTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.database_path = Path(self.temporary_directory.name) / "analysis.sqlite3"
        import_initial_data(self.database_path, DATA_DIR)

    def tearDown(self):
        self.temporary_directory.cleanup()

    def _context_and_catalog(self, connection):
        context = _load_analysis_context(connection, "RC-6001")
        _safe_context, excerpt_catalog = prepare_analysis_context(context)
        return context, excerpt_catalog

    def _compact_response(self, line_id, excerpt_id):
        return {
            "proposed_route": "MANUAL_REVIEW",
            "item_claims": [
                {
                    "line_id": line_id,
                    "candidate_line_ids": [],
                    "reason_code": "UNKNOWN",
                    "reason_detail": None,
                    "reason_excerpt_id": None,
                    "relevance": "Позиция указана в обращении.",
                }
            ],
            "fact_claims": [
                {
                    "item_line_id": None,
                    "key": "condition_description",
                    "value": "Описание из сообщения клиента.",
                    "excerpt_id": excerpt_id,
                }
            ],
            "risk_claims": [],
        }

    def test_assembles_trusted_sku_and_exact_quote_from_excerpt_id(self):
        with closing(connect_database(self.database_path)) as connection:
            context, excerpt_catalog = self._context_and_catalog(connection)
            excerpt_id, excerpt = next(iter(excerpt_catalog.items()))
            line_id = context["order"]["items"][0]["line_id"]

            response = assemble_full_response(
                connection,
                context,
                self._compact_response(line_id, excerpt_id),
                excerpt_catalog,
            )

        model = response["model_result"]
        self.assertEqual(model["items"][0]["sku"], context["order"]["items"][0]["sku"])
        self.assertEqual(model["facts"][0]["source"]["ref"], excerpt["ref"])
        self.assertEqual(model["facts"][0]["source"]["quote"], excerpt["quote"])
        self.assertEqual(model["facts"][0]["source"]["field"], "body")

    def test_rejects_unknown_excerpt_id(self):
        with closing(connect_database(self.database_path)) as connection:
            context, excerpt_catalog = self._context_and_catalog(connection)
            line_id = context["order"]["items"][0]["line_id"]
            compact_response = self._compact_response(line_id, "unknown:excerpt")

            with self.assertRaises(AIClientError) as raised:
                assemble_full_response(
                    connection,
                    context,
                    compact_response,
                    excerpt_catalog,
                )

        self.assertEqual(raised.exception.code, "invalid_model_claims")
        self.assertEqual(
            raised.exception.diagnostic,
            {
                "field": "fact_claims[0].excerpt_id",
                "violation": "unknown_excerpt_id",
                "expected": "ID present in the prepared citable excerpt catalog",
                "actual": {
                    "type": "string",
                    "catalog_match": False,
                    "length": len("unknown:excerpt"),
                },
            },
        )
        self.assertNotIn("unknown:excerpt", repr(raised.exception.diagnostic))


if __name__ == "__main__":
    unittest.main()
