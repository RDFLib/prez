from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import httpx
import pytest
from rdflib import URIRef

from prez.cache import prefix_graph
from prez.config import settings
from prez.repositories.remote_sparql import RemoteSparqlRepo
from prez.services.curie_functions import get_curie_id_for_uri

DATA_FILE = (
    Path(__file__).parent.parent / "test_data" / "issue_464" / "BoreholePurpose.ttl"
)


@pytest.fixture
def remote_repo():
    """A remote repo which RDF responses carry the data's @prefix declarations,
    like Fuseki does for prefixes stored when Turtle files are loaded."""
    client = Mock(spec=httpx.AsyncClient)
    response = Mock(spec=httpx.Response)
    response.status_code = 200
    response.headers = {"content-type": "text/turtle"}
    response.aread = AsyncMock(return_value=DATA_FILE.read_bytes())
    client.build_request.return_value = Mock()
    client.send.return_value = response
    with patch.object(settings, "sparql_endpoint", "http://test-sparql-endpoint.com"):
        return RemoteSparqlRepo(client)


@pytest.mark.asyncio
async def test_issue_464(remote_repo):
    """
    https://github.com/RDFLib/prez/issues/464
    Parsing an RDF query response must not bind the response's @prefix declarations
    into prefix_graph. Doing so rebinds namespaces that already have a generated
    prefix, so cached curies (e.g. ns3:BoreholePurpose) no longer expand.
    """
    # Namespaces of the below two differ in the data (gavoc: and :)
    # They start with the same string, so this tests different parts of a link
    scheme = URIRef("https://pid.geoscience.gov.au/def/voc/ga/BoreholePurpose")
    concept = URIRef(
        "https://pid.geoscience.gov.au/def/voc/ga/BoreholePurpose/geochemistry"
    )

    # Curies generated at startup
    curies = {iri: get_curie_id_for_uri(iri) for iri in (scheme, concept)}
    bindings_before = set(prefix_graph.namespaces())
    prefix_for_ns = {ns: prefix for prefix, ns in bindings_before}

    # Check response declares different prefixes for namespaces Prez has already bound
    # But cached curies are still the ones generated initially and expand properly
    result, _ = await remote_repo.send_queries([f"DESCRIBE <{scheme}>"], [])

    assert any(
        ns in prefix_for_ns and prefix_for_ns[ns] != prefix
        for prefix, ns in result.namespaces()
    )

    assert set(prefix_graph.namespaces()) == bindings_before
    for iri, curie in curies.items():
        assert get_curie_id_for_uri(iri) == curie
        assert URIRef(prefix_graph.namespace_manager.expand_curie(curie)) == iri
