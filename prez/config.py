from enum import Enum
from os import environ
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple, Union

import toml
from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings
from rdflib import DCTERMS, RDF, RDFS, SDO, SOSA, URIRef
from rdflib.namespace import SKOS

from prez.enums import SearchMethod
from prez.reference_data.prez_ns import EP, REG, TERN


class SparqlRepoType(str, Enum):
    #: SPARQL endpoint
    remote: str = "remote"
    #: Pyoxigraph store with persistent on-disk storage
    pyoxigraph_persistent: str = "pyoxigraph_persistent"
    #: Pyoxigraph store in memory with optional loading of RDF from Turtle files
    pyoxigraph_memory: str = "pyoxigraph_memory"
    #: oxrdflib store in memory with optional loading of RDF from Turtle files
    oxrdflib: str = "oxrdflib"


class Settings(BaseSettings):
    """
    sparql_endpoint: Read-only SPARQL endpoint for Prez
    sparql_username: A username for the Prez SPARQL endpoint, if required by the RDF DB
    sparql_password:  A password for the Prez SPARQL endpoint, if required by the RDF DB
    protocol: The protocol used to deliver Prez. Usually 'http', could be 'https'.
    host: Prez' host domain name. Usually 'localhost' but could be anything
    port: The port Prez is made accessible on. Default is 8000, could be 80 or anything else that your system has permission to use
    system_uri: Documentation property. An IRI for the Prez system as a whole. This value appears in the landing page RDF delivered by Prez ('/')
    listing_count_limit: The maximum number of items to count for a listing endpoint. Counts greater than this limit will be returned as ">N" where N is the limit.
    log_level: Minimum severity emitted by Prez.
    log_format: Stdout format, either console or json.
    otel_enabled: Enable OpenTelemetry traces, metrics and logs. Requires the "otel"
        extra. Exporters are configured with the standard OTEL_* environment variables.
    prez_title:
    prez_desc:
    prez_version:
    """

    sparql_endpoint: Optional[str] = None
    sparql_username: Optional[str] = None
    sparql_password: Optional[str] = None
    protocol: str = "http"
    host: str = "localhost"
    port: int = 8000
    curie_separator: str = ":"
    system_uri: Optional[str] = f"{protocol}://{host}:{port}"
    order_lists_by_label: bool = True
    listing_count_limit: int = 100
    search_count_limit: int = 10
    label_predicates: list = [
        SKOS.prefLabel,
        DCTERMS.title,
        RDFS.label,
        SDO.name,
    ]
    description_predicates: list = [
        SKOS.definition,
        DCTERMS.description,
        SDO.description,
    ]
    provenance_predicates: list = [DCTERMS.provenance]
    value_predicates: list = [SOSA.hasSimpleResult, TERN.hasSimpleValue, RDF.value]
    search_predicates: list = [
        RDFS.label,
        SKOS.prefLabel,
        SKOS.altLabel,
        SKOS.hiddenLabel,
        SDO.name,
        DCTERMS.title,
    ]
    other_predicates: list = [SDO.color, REG.status]
    sparql_repo_type: SparqlRepoType = SparqlRepoType.remote
    sparql_timeout: int = 60
    sparql_timeout_param_name: Optional[str] = "timeout"
    pyoxigraph_data_dir: str = "pyoxigraph_data_dir"
    log_level: str = "INFO"
    log_format: str = "console"
    otel_enabled: bool = False
    prez_title: Optional[str] = "Prez"
    prez_desc: Optional[str] = (
        "A web framework API for delivering Linked Data. It provides read-only access to "
        "Knowledge Graph data which can be subset according to information profiles."
    )
    prez_version: Optional[str] = None
    prez_contact: Optional[Dict[str, Union[str, Any]]] = None
    disable_prefix_generation: bool = False
    default_language: str = "en"
    endpoint_structure: Optional[Tuple[str, ...]] = ("catalogs", "collections", "items")
    system_endpoints: Optional[List[URIRef]] = [
        EP["system/profile-listing"],
        EP["system/profile-object"],
    ]
    enable_sparql_endpoint: bool = False
    sparql_allow_service_clause: bool = False
    enable_ogc_features: bool = True
    ogc_features_mount_path: str = (
        "/catalogs/{catalogId}/collections/{recordsCollectionId}/features"
    )
    custom_endpoints: bool = False
    configuration_mode: bool = False
    temporal_predicate: Optional[URIRef] = SDO.temporal
    prez_ui_url: Optional[str] = None
    search_method: SearchMethod = SearchMethod.DEFAULT
    required_header: dict[str, str] | None = None
    proxy_headers: bool = False
    forwarded_allow_ips: str = "127.0.0.1"
    root_path: str = ""
    use_path_aliases: bool = False
    minimal_link_headers: bool = False
    # Upper bound for total response header bytes. Set to 0 to disable trimming.
    response_headers_max_bytes: int = 60000
    spatial_query_format: Literal["geosparql", "qlever", "graphdb"] = "geosparql"
    search_uses_listing_count_limit: bool = False
    # Minimum response size in bytes for gzip compression. Set to -1 to disable compression.
    gzip_min_size: int = 1000
    # If True, allow a single rdfs:subClassOf hop when selecting profiles. If False, exact class only.
    profile_constraint_allow_subclass: bool = False
    # Shared Lucene/FTS hit limit. For Fuseki FTS this is appended to text:query.
    # For Jena Lucene JSON this caps the Lucene hit window. When unset, the request `limit` is used.
    fts_limit: Optional[int] = None
    enable_cql_jena_lucene_json: bool = False
    # If True, Jena Lucene listing queries omit the outer SPARQL LIMIT/OFFSET and rely on Lucene pagination pushdown.
    # This should remain enabled when filters/sorting are fully handled in Lucene/CQL.
    lucene_limit_offset_pushdown: bool = True
    lucene_index_name: str = "default"
    lucene_search_fields: str | list[str] = "default"
    jena_fuseki_dataset_name: Optional[str] = None
    jena_assembler_path: Optional[str] = None
    listing_count_on_demand: bool = False

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, v):
        normalized = v.upper()
        if normalized not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError(
                "log_level must be DEBUG, INFO, WARNING, ERROR, or CRITICAL"
            )
        return normalized

    @field_validator("log_format")
    @classmethod
    def validate_log_format(cls, v):
        normalized = v.lower()
        if normalized not in {"console", "json"}:
            raise ValueError("log_format must be console or json")
        return normalized

    @field_validator("prez_version")
    @classmethod
    def get_version(cls, v):
        if v:
            return v
        version = environ.get("PREZ_VERSION")
        if version:
            return version

        if version is None or version == "":
            possible_locations = (
                # dir above /prez, this is present in dev environments
                # this is also used by derived projects to override the app version
                Path(__file__).parent.parent,
                # _inside_ /prez module, this is present in wheel builds
                Path(__file__).parent,
            )
            p: Path
            for p in possible_locations:
                if (p / "pyproject.toml").exists():
                    values = toml.load(p / "pyproject.toml")["tool"]["poetry"][
                        "version"
                    ]
                    return values
            else:
                raise RuntimeError(
                    "PREZ_VERSION not set, and cannot find a pyproject.toml to extract the version."
                )

    @field_validator(
        "label_predicates",
        "description_predicates",
        "provenance_predicates",
        "search_predicates",
        "other_predicates",
    )
    def validate_predicates(cls, v):
        try:
            v = [URIRef(predicate) for predicate in v]
        except ValueError as e:
            raise ValueError(
                "Could not parse predicates. predicates must be valid URIs no prefixes allowed "
                f"original message: {e}"
            )
        return v

    @field_validator("fts_limit")
    @classmethod
    def validate_fts_limit(cls, v):
        if v is None:
            return v
        if v <= 0:
            raise ValueError("fts_limit must be a positive integer")
        return v

    @field_validator("response_headers_max_bytes")
    @classmethod
    def validate_response_headers_max_bytes(cls, v):
        if v < 0:
            raise ValueError(
                "response_headers_max_bytes must be greater than or equal to 0"
            )
        return v

    @field_validator("lucene_index_name")
    @classmethod
    def validate_lucene_index_name(cls, v):
        if not v.strip():
            raise ValueError("lucene_index_name must be a non-empty string")
        return v

    @field_validator("lucene_search_fields")
    @classmethod
    def validate_lucene_search_fields(cls, v):
        if isinstance(v, str):
            normalized = v.strip()
            if not normalized:
                raise ValueError(
                    "lucene_search_fields must be 'default' or a non-empty list of strings"
                )
            return normalized
        if isinstance(v, list):
            normalized = []
            for field in v:
                if not isinstance(field, str) or not field.strip():
                    raise ValueError(
                        "lucene_search_fields must be 'default' or a non-empty list of strings"
                    )
                normalized.append(field.strip())
            if not normalized:
                raise ValueError(
                    "lucene_search_fields must be 'default' or a non-empty list of strings"
                )
            return normalized
        raise ValueError(
            "lucene_search_fields must be 'default' or a non-empty list of strings"
        )

    @field_validator("jena_assembler_path")
    @classmethod
    def validate_jena_assembler_path(cls, v):
        if v is None:
            return v
        if not v.strip():
            raise ValueError("jena_assembler_path must be a non-empty string")
        return v

    @model_validator(mode="after")
    def validate_lucene_settings(self):
        if self.enable_cql_jena_lucene_json:
            if self.sparql_repo_type != SparqlRepoType.remote:
                raise ValueError(
                    "enable_cql_jena_lucene_json requires sparql_repo_type=remote"
                )
        return self


settings = Settings()


def get_reference_data_dir() -> Path:
    """
    Get the reference_data directory path.

    Returns the path from PREZ_REFERENCE_DATA_DIR environment variable if set,
    otherwise returns the default location relative to this file.

    This allows for runtime configuration merging in Docker containers where
    custom reference_data can be mounted and merged with defaults.
    """
    custom_path = environ.get("PREZ_REFERENCE_DATA_DIR")
    if custom_path:
        return Path(custom_path)
    # Default: use the reference_data directory within the prez package
    return Path(__file__).parent / "reference_data"
