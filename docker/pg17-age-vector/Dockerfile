FROM pgvector/pgvector:pg17

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential \
        git \
        flex \
        bison \
        ca-certificates \
        postgresql-server-dev-17 \
    && rm -rf /var/lib/apt/lists/*

RUN git clone --depth 1 --branch release/PG17/1.7.0 https://github.com/apache/age.git /tmp/age \
    && cd /tmp/age \
    && make PG_CONFIG=/usr/lib/postgresql/17/bin/pg_config \
    && make PG_CONFIG=/usr/lib/postgresql/17/bin/pg_config install \
    && rm -rf /tmp/age
