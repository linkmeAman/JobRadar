"""The one skill taxonomy shared by resume profiling, matching, and market data.

Canonical terms are lowercase. Every consumer matches a term with
``term_pattern`` against the original-case text, so everyday words such as
"go" and "react" only count in their technical spelling.
"""

from __future__ import annotations

import re
from functools import lru_cache

# Canonical term -> (category, aliases). Keep the list explicit and versioned:
# changing it changes market requirement extraction (``market.EXTRACTOR_VERSION``)
# and resume profiles (``resume_profile.PROFILE_VERSION``).
TAXONOMY: dict[str, tuple[str, tuple[str, ...]]] = {
    "python": ("language", ("python",)),
    "go": ("language", ("golang",)),
    "javascript": ("language", ("javascript",)),
    "typescript": ("language", ("typescript",)),
    "java": ("language", ("java",)),
    "php": ("language", ("php",)),
    "rust": ("language", ("rustlang", "rust-lang")),
    "c++": ("language", ("c++",)),
    "c#": ("language", ("c#", "csharp")),
    "kotlin": ("language", ("kotlin",)),
    "scala": ("language", ("scala",)),
    "ruby": ("language", ("ruby on rails",)),
    "fastapi": ("framework", ("fastapi",)),
    "django": ("framework", ("django",)),
    "flask": ("framework", ("flask",)),
    "react": ("framework", ("react.js", "reactjs")),
    "next.js": ("framework", ("next.js", "nextjs")),
    "pydantic": ("framework", ("pydantic",)),
    "node.js": ("framework", ("node.js", "nodejs")),
    "express": ("framework", ("express.js", "expressjs")),
    "nestjs": ("framework", ("nestjs", "nest.js")),
    "spring boot": ("framework", ("spring boot", "springboot")),
    "angular": ("framework", ("angularjs", "angular.js")),
    "vue": ("framework", ("vue", "vue.js", "vuejs")),
    "celery": ("framework", ("celery beat", "celery worker", "celery workers")),
    "sqlalchemy": ("framework", ("sqlalchemy",)),
    "postgresql": ("database", ("postgresql", "postgres")),
    "mysql": ("database", ("mysql",)),
    "mongodb": ("database", ("mongodb",)),
    "redis": ("database", ("redis",)),
    "sql": ("database", ("sql",)),
    "elasticsearch": ("database", ("elasticsearch", "elastic search")),
    "dynamodb": ("database", ("dynamodb",)),
    "cassandra": ("database", ("cassandra",)),
    "sqlite": ("database", ("sqlite", "sqlite3")),
    "snowflake": ("database", ("snowflake",)),
    "bigquery": ("database", ("bigquery", "big query")),
    "vector database": (
        "database",
        (
            "vector database", "vector databases", "vector db", "vector store",
            "pgvector", "pinecone", "qdrant", "weaviate", "milvus", "chromadb",
        ),
    ),
    "aws": ("cloud", ("aws", "amazon web services")),
    "azure": ("cloud", ("azure",)),
    "gcp": ("cloud", ("gcp", "google cloud platform")),
    "s3": ("cloud", ("s3",)),
    "ec2": ("cloud", ("ec2",)),
    "aws lambda": ("cloud", ("aws lambda", "amazon lambda")),
    "docker": ("infrastructure", ("docker",)),
    "kubernetes": ("infrastructure", ("kubernetes", "k8s")),
    "terraform": ("infrastructure", ("terraform",)),
    "linux": ("infrastructure", ("linux",)),
    "nginx": ("infrastructure", ("nginx",)),
    "systemd": ("infrastructure", ("systemd",)),
    "ci/cd": ("infrastructure", ("ci/cd", "continuous integration")),
    "ansible": ("infrastructure", ("ansible",)),
    "helm": ("infrastructure", ("helm chart", "helm charts")),
    "jenkins": ("infrastructure", ("jenkins",)),
    "github actions": ("infrastructure", ("github actions",)),
    "gitlab ci": ("infrastructure", ("gitlab ci", "gitlab-ci")),
    "kafka": ("messaging", ("kafka", "apache kafka")),
    "rabbitmq": ("messaging", ("rabbitmq",)),
    "sqs": ("messaging", ("sqs",)),
    "mqtt": ("messaging", ("mqtt",)),
    "grpc": ("architecture", ("grpc",)),
    "graphql": ("architecture", ("graphql",)),
    "rest api": (
        "architecture",
        ("rest api", "rest apis", "restful api", "restful apis", "restful services"),
    ),
    "websocket": ("architecture", ("websocket", "websockets")),
    "microservices": ("architecture", ("microservices", "micro-services")),
    "distributed systems": ("architecture", ("distributed systems",)),
    "system design": ("architecture", ("system design",)),
    "api design": ("architecture", ("api design",)),
    "pytest": ("testing", ("pytest",)),
    "unit testing": ("testing", ("unit testing", "unit tests")),
    "observability": ("observability", ("observability",)),
    "prometheus": ("observability", ("prometheus",)),
    "grafana": ("observability", ("grafana",)),
    "datadog": ("observability", ("datadog",)),
    "opentelemetry": ("observability", ("opentelemetry", "open telemetry")),
    "elk stack": ("observability", ("elk stack", "kibana", "logstash")),
    "oauth": ("security", ("oauth", "oauth2")),
    "jwt": ("security", ("jwt", "json web token")),
    "rbac": (
        "security",
        ("rbac", "role-based access control", "role based access control"),
    ),
    "llm": ("ai", ("llm", "llms", "large language model", "large language models")),
    "machine learning": ("ai", ("machine learning",)),
    "pytorch": ("ai", ("pytorch",)),
    "tensorflow": ("ai", ("tensorflow",)),
    "scikit-learn": ("ai", ("scikit-learn", "sklearn", "scikit learn")),
    "langchain": ("ai", ("langchain",)),
    "langgraph": ("ai", ("langgraph",)),
    "rag": (
        "ai", ("retrieval-augmented generation", "retrieval augmented generation")
    ),
    "openai api": ("ai", ("openai api", "openai apis", "openai sdk")),
    "prompt engineering": ("ai", ("prompt engineering",)),
    "mcp": ("ai", ("model context protocol",)),
    "airflow": ("data", ("airflow",)),
    "spark": ("data", ("apache spark", "pyspark", "spark sql")),
    "pandas": ("data", ("pandas",)),
    "numpy": ("data", ("numpy",)),
    "etl": ("data", ("etl",)),
    "raspberry pi": ("embedded", ("raspberry pi",)),
    "iot": ("embedded", ("iot", "internet of things")),
}

# Terms that are also everyday English words count only in their technical
# casing, and not before words that make them a verb ("go above", "react to").
CASED_ALIASES: dict[str, tuple[str, str]] = {
    "go": ("Go", "to|above|beyond|ahead|live|back|through|over|out"),
    "react": ("React", "to|quickly|fast|swiftly|calmly"),
    "rust": ("Rust", "belt|removal|proof|resistant|prevention"),
    "ruby": ("Ruby", "red|tuesday"),
    "angular": ("Angular", "momentum|velocity"),
    "celery": ("Celery", "sticks?|juice|salt|root"),
    "helm": ("Helm", "the|a|an|our|your|this|new|of"),
    # A verb in most prose, so only these words may follow it.
    "spark": (
        "Spark",
        r"(?!(?:jobs?|streaming|structured|sql|core|mllib|etl|data|clusters?|pipelines?|"
        r"applications?|developer|engineer|experience|and|or|on|for|with|in|to|at|as|is|"
        r"via|using|based)\b)[a-z]+",
    ),
    "rag": ("RAG", "status|ratings?|reports?"),
    "mcp": ("MCP", "certified|certifications?"),
    "elk stack": ("ELK", "hunting"),
}

# Names too common in prose even when capitalised ("Express interest", "Lambda
# School") also count as one whole item of a list ("Node.js, Express, Redis").
LIST_ITEM_ALIASES: dict[str, str] = {"express": "Express", "aws lambda": "Lambda"}

# Employer-facing spelling for canonical terms; unlisted terms read as-is.
DISPLAY_NAMES: dict[str, str] = {
    "python": "Python", "go": "Go", "javascript": "JavaScript",
    "typescript": "TypeScript", "java": "Java", "php": "PHP",
    "fastapi": "FastAPI", "django": "Django", "flask": "Flask", "react": "React",
    "next.js": "Next.js", "pydantic": "Pydantic",
    "postgresql": "PostgreSQL", "mysql": "MySQL", "mongodb": "MongoDB",
    "redis": "Redis", "sql": "SQL", "aws": "AWS", "azure": "Azure", "gcp": "GCP",
    "docker": "Docker", "kubernetes": "Kubernetes", "terraform": "Terraform",
    "linux": "Linux", "nginx": "Nginx", "systemd": "systemd", "ci/cd": "CI/CD",
    "kafka": "Kafka", "rabbitmq": "RabbitMQ", "grpc": "gRPC", "graphql": "GraphQL",
    "rest api": "REST APIs", "websocket": "WebSocket", "api design": "API design",
    "prometheus": "Prometheus", "grafana": "Grafana", "oauth": "OAuth",
    "jwt": "JWT", "rbac": "RBAC", "llm": "LLMs",
    "rust": "Rust", "c++": "C++", "c#": "C#", "kotlin": "Kotlin", "scala": "Scala",
    "ruby": "Ruby", "node.js": "Node.js", "express": "Express.js",
    "nestjs": "NestJS", "spring boot": "Spring Boot", "angular": "Angular",
    "vue": "Vue.js", "celery": "Celery", "sqlalchemy": "SQLAlchemy",
    "elasticsearch": "Elasticsearch", "dynamodb": "DynamoDB",
    "cassandra": "Cassandra", "sqlite": "SQLite", "snowflake": "Snowflake",
    "bigquery": "BigQuery", "vector database": "vector databases", "s3": "S3",
    "ec2": "EC2", "aws lambda": "AWS Lambda", "ansible": "Ansible", "helm": "Helm",
    "jenkins": "Jenkins", "github actions": "GitHub Actions",
    "gitlab ci": "GitLab CI", "sqs": "SQS", "mqtt": "MQTT", "datadog": "Datadog",
    "opentelemetry": "OpenTelemetry", "elk stack": "ELK stack",
    "pytorch": "PyTorch", "tensorflow": "TensorFlow",
    "scikit-learn": "scikit-learn", "langchain": "LangChain",
    "langgraph": "LangGraph", "rag": "RAG", "openai api": "OpenAI API",
    "mcp": "MCP", "airflow": "Airflow", "spark": "Spark", "pandas": "pandas",
    "numpy": "NumPy", "etl": "ETL", "raspberry pi": "Raspberry Pi", "iot": "IoT",
}

# Every accepted lowercase spelling (canonical term or alias) -> canonical term.
_SPELLINGS: dict[str, str] = {
    spelling: term
    for term, (_category, aliases) in TAXONOMY.items()
    for spelling in (term, *aliases)
}


@lru_cache(maxsize=256)
def term_pattern(term: str) -> re.Pattern[str]:
    """Return one token-aware pattern for every accepted spelling of a term.

    Match it against original-case text. Unknown terms match themselves,
    case-insensitively, on alphanumeric token boundaries.
    """
    aliases = TAXONOMY.get(term, ("", (term,)))[1]
    # "C++17" and "C#12" are versions of a name that ends in a symbol.
    parts = [
        rf"(?i:(?<![A-Za-z0-9]){re.escape(alias)}"
        rf"(?![A-Za-z{'0-9' if alias[-1].isalnum() else '+#'}]))"
        for alias in aliases
    ]
    if term in CASED_ALIASES:
        cased, verb_followers = CASED_ALIASES[term]
        parts.append(
            rf"(?<![A-Za-z0-9.\-])(?:{cased}|{cased.upper()})(?![A-Za-z0-9\-])"
            rf"(?!\s+(?i:{verb_followers})\b)"
        )
    if term in LIST_ITEM_ALIASES:
        parts.append(
            rf"(?:^|(?<=[,/|;:(•\n])|(?<=[,/|;:(•] )){LIST_ITEM_ALIASES[term]}"
            r"(?=\s*(?:[,/|;)•\n]|$)|\.(?:\s|$))"
        )
    return re.compile("|".join(parts))


def display_name(term: str) -> str:
    """Return the conventional spelling of a canonical term for employers."""
    return DISPLAY_NAMES.get(term, term)


def canonical_term(value: str) -> str | None:
    """Return the canonical term for a term or alias, or None if unknown."""
    return _SPELLINGS.get(str(value).strip().lower())


def category(term: str) -> str | None:
    """Return the taxonomy category of a canonical term, or None if unknown."""
    entry = TAXONOMY.get(term)
    return entry[0] if entry else None


def find_terms(text: str) -> list[str]:
    """Return canonical terms present in original-case text, in taxonomy order."""
    return [term for term in TAXONOMY if term_pattern(term).search(text)]
