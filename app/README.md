This documentation provides a comprehensive technical overview of the **Relational-Semantic Hybrid SQL Agent**. This system is designed to generate complex, multi-table, cross-database SQL queries from natural language, optimized specifically for **Apache Superset Virtual Datasets**.

---

### 1. System Philosophy
Most Text-to-SQL systems fail on proprietary schemas because they rely on the LLM's internal memory. This system replaces "memory" with a **Physical Blueprint**.
*   **Vector RAG** provides the **Discovery** (finding which business concepts map to which cryptic tables).
*   **Graph (AGE)** provides the **Topography** (finding the physical wiring/JOIN paths between those tables).
*   **LLM** acts only as a **Translator** (converting the human query into SQL using the provided blueprint).

---

### 2. The Ingestion Pipeline (The Knowledge Base)
Before querying, the system "learns" the database through a multi-stage ingestion process.

#### A. Live Inspection
Using `SQLAlchemy`, the system connects to the source databases to extract the absolute truth of the schema: Column names, data types, Primary Keys, and Foreign Keys.

#### B. Triple-Representational Chunking
Each table is broken into three distinct "Evidence Types":
1.  **Table Chunks (The Payload):** Contains a technical summary and the full `CREATE TABLE` DDL statement stored in JSON metadata.
2.  **Column Chunks (The Scouts):** Tiny snippets for every single column (e.g., *"Column city in table cmn_location"*). This avoids **Vector Dilution**.
3.  **Semantic Chunks (The Bait):** High-level business summaries (e.g., *"Use this table for payroll and tax questions"*) derived from a provided JSON description file.

#### C. Graph Topography (Apache AGE)
The system treats tables as **Nodes** and Foreign Keys as **Edges**. This graph is stored in Apache AGE, allowing the system to mathematically calculate the shortest path between any two disconnected tables at query time.

---

### 3. The Query Flow (The LangGraph Logic)
The system uses an asynchronous, node-based flow to build the LLM's context.

#### Node 1: Multi-Bucket Retrieval
Instead of a single search, the system performs two parallel vector searches:
*   **Bucket A:** Finds the Top 12 most relevant **Tables/Semantics**.
*   **Bucket B:** Finds the Top 50 most relevant **Columns**.
*   *Result:* A list of "Anchor Tables" that represent the nouns in the user's query.

#### Node 2: Graph Expansion (The Bridge Discovery)
The system takes the Anchor Tables and queries the AGE Graph using a **3-hop undirected search**.
*   **Logic:** If the user asks for "Incidents in Greensboro," Vector finds `incident` and `cmn_location`. The Graph finds that they connect via `sys_user`. 
*   **Action:** `sys_user` is programmatically injected into the context as a "Bridge Table."

#### Node 3: Global Cross-Encoder Reranking
All retrieved chunks (Vector + Graph) are passed to a **Cross-Encoder Reranker** (`ms-marco-MiniLM-L-6-v2`).
*   **Winner-Takes-All Table Grouping:** Chunks are grouped by table. A table’s overall rank is determined by its **single best-performing chunk**. 
*   **Benefit:** If one obscure column matches a query keyword perfectly, the entire table and its DDL are prioritized.

#### Node 4: JIT (Just-In-Time) Context Assembly
The system constructs an **Ultra-Dense, Machine-Optimized** string for the LLM.
1.  **DDL Guarantee:** The system ignores vector scores and force-fetches the physical `CREATE TABLE` DDL for the top 10 tables.
2.  **Global Join Plan:** Every valid join path found by the graph is listed at the top of the prompt.
3.  **Whitespace Compression:** All newlines, tabs, and extra spaces are stripped. Tags (e.g., `DDL:`, `DOC:`, `CLUES:`) are used to separate logic. This saves ~25% of the token window.

#### Node 5: SQL Generation & Guarding
The LLM (GPT-4o) receives the dense blueprint.
*   **Rule Enforcement:** The system prompt forbids the LLM from inventing columns. It must use the provided DDL.
*   **Enum Baking:** Descriptions contain integer mappings (e.g., `1=New`), allowing the LLM to write `WHERE state = 1` accurately.
*   **SQL Guard:** The final output is checked against a regex-based read-only guard that strips comments to prevent false positives.

---

### 4. Technical Specifications & Optimization

| Component | Technology | Optimization |
| :--- | :--- | :--- |
| **Embedding** | `all-MiniLM-L6-v2` | Dense vectors (384-dim) for fast local CPU inference. |
| **Reranker** | `ms-marco-MiniLM-L-6` | Cross-Encoder for high-precision ranking (Logit scoring). |
| **Graph** | `Apache AGE (Postgres)` | 3-hop undirected pathfinding to resolve "Hidden Joins." |
| **Storage** | `pgvector` | HNSW indexing for sub-second similarity search. |
| **Orchestration** | `LangGraph` | State-managed DAG for deterministic execution. |

---

### 5. Implementation Strengths for Dashboards
1.  **Cross-DB Capability:** Because the Graph and Vector storage uses `database.schema.table` prefixes, the system seamlessly handles joins across multiple databases (e.g., Joining ServiceNow data with a private HR database).
2.  **Superset Integration:** The generated SQL uses CTEs (`WITH` clauses) and snake_case aliasing, making it immediately compatible as a Superset Virtual Dataset.
3.  **Zero Hallucination Path:** By providing the physical DDL and the Graph-derived Join Plan in a single dense context, the LLM is never required to "guess" how the data is connected.

---

### 6. Summary of Current Logic Fixes
*   **Negative Scores:** Handled as Logit outputs from the Cross-Encoder; ranking remains accurate.
*   **Context Length:** Controlled via **Table-level grouping** (Top 10 tables) and **Evidence Pruning** (keeping only PKs, FKs, and relevant vector hits).
*   **Bridge Visibility:** `hops: 1, 2, 3` are preserved to ensure the LLM sees the complete chain required for deep snowflake joins.