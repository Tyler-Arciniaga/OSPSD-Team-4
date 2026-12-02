### Stage: declared (1222 requests)

**API requests**

| Operation | Count | Failures | p50 (ms) | p95 (ms) | p99 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| `GET /v1/connections` | 284 | 0 | 26 | 60 | 112 |
| `GET /v1/issue-status` | 284 | 0 | 24 | 71 | 108 |
| `GET /v1/me` | 282 | 0 | 28 | 68 | 157 |
| `POST /v1/focus-day (confirm)` | 24 | 0 | 20 | 29 | 162 |
| `POST /v1/focus-day (propose)` | 24 | 0 | 28 | 80 | 84 |
| **all** | 898 | 0 | 26 | 70 | 125 |

**Agent tasks**

| Operation | Count | Failures | p50 (ms) | p95 (ms) | p99 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| `agent task (focus)` | 15 | 0 | 1977 | 2199 | 2199 |
| `agent task (lookup)` | 24 | 0 | 2056 | 2284 | 2423 |
| `agent task (progress)` | 5 | 0 | 1976 | 2067 | 2067 |
| **all** | 44 | 0 | 2004 | 2238 | 2423 |

**Section 9 checks**

| Operation | Count | Failures | p50 (ms) | p95 (ms) | p99 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| `check: agent-context is the user's own` | 119 | 0 | 6 | 14 | 21 |
| `check: another user's issue is not found` | 119 | 0 | 32 | 71 | 119 |
| `check: confirm with an unknown approval` | 24 | 0 | 43 | 113 | 214 |
| `check: confirm with another user's approval` | 18 | 0 | 13 | 33 | 33 |
| **all** | 280 | 0 | 13 | 68 | 119 |

### Stage: burst (757 requests)

**API requests**

| Operation | Count | Failures | p50 (ms) | p95 (ms) | p99 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| `GET /v1/connections` | 180 | 0 | 22 | 65 | 146 |
| `GET /v1/issue-status` | 162 | 0 | 24 | 79 | 100 |
| `GET /v1/me` | 153 | 0 | 30 | 117 | 190 |
| `POST /v1/focus-day (confirm)` | 24 | 0 | 26 | 91 | 101 |
| `POST /v1/focus-day (propose)` | 24 | 0 | 32 | 55 | 73 |
| **all** | 543 | 0 | 26 | 79 | 147 |

**Agent tasks**

| Operation | Count | Failures | p50 (ms) | p95 (ms) | p99 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| `agent task (focus)` | 2 | 0 | 2068 | 2156 | 2156 |
| `agent task (lookup)` | 6 | 0 | 1986 | 2288 | 2288 |
| `agent task (progress)` | 4 | 0 | 2010 | 2460 | 2460 |
| `agent task retry (focus)` | 1 | 0 | 1957 | 1957 | 1957 |
| `agent task retry (lookup)` | 1 | 0 | 1877 | 1877 | 1877 |
| **all** | 14 | 0 | 2010 | 2460 | 2460 |

**429 rejections (not failures)**

| Operation | Count | Failures | p50 (ms) | p95 (ms) | p99 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| `429 agent_busy: agent task (focus)` | 2 | 0 | 237 | 369 | 369 |
| `429 agent_busy: agent task (lookup)` | 13 | 0 | 266 | 355 | 355 |
| **all** | 15 | 0 | 266 | 369 | 369 |

**Section 9 checks**

| Operation | Count | Failures | p50 (ms) | p95 (ms) | p99 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| `check: agent-context is the user's own` | 69 | 0 | 6 | 13 | 14 |
| `check: another user's issue is not found` | 69 | 0 | 14 | 65 | 130 |
| `check: confirm with an unknown approval` | 24 | 0 | 48 | 128 | 192 |
| `check: confirm with another user's approval` | 23 | 0 | 19 | 40 | 97 |
| **all** | 185 | 0 | 11 | 87 | 130 |

### Stage: after (161 requests)

**API requests**

| Operation | Count | Failures | p50 (ms) | p95 (ms) | p99 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| `GET /v1/connections` | 40 | 0 | 42 | 71 | 89 |
| `GET /v1/issue-status` | 40 | 0 | 40 | 72 | 139 |
| `GET /v1/me` | 40 | 0 | 41 | 78 | 144 |
| **all** | 120 | 0 | 41 | 75 | 139 |

**Agent tasks**

| Operation | Count | Failures | p50 (ms) | p95 (ms) | p99 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| `agent task (lookup)` | 4 | 0 | 1965 | 2363 | 2363 |
| `agent task (progress)` | 1 | 0 | 1851 | 1851 | 1851 |
| **all** | 5 | 0 | 1965 | 2363 | 2363 |

**429 rejections (not failures)**

| Operation | Count | Failures | p50 (ms) | p95 (ms) | p99 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| `429 agent_busy: agent task (focus)` | 1 | 0 | 29 | 29 | 29 |
| `429 agent_busy: agent task (lookup)` | 1 | 0 | 90 | 90 | 90 |
| `429 agent_busy: agent task (progress)` | 2 | 0 | 103 | 153 | 153 |
| **all** | 4 | 0 | 90 | 153 | 153 |

**Section 9 checks**

| Operation | Count | Failures | p50 (ms) | p95 (ms) | p99 (ms) |
| --- | ---: | ---: | ---: | ---: | ---: |
| `check: agent-context is the user's own` | 16 | 0 | 6 | 16 | 16 |
| `check: another user's issue is not found` | 16 | 0 | 13 | 102 | 102 |
| **all** | 32 | 0 | 10 | 54 | 102 |

