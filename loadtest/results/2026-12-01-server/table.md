| Users | Endpoint | Requests | req/s | p50 ms | p95 ms | p99 ms | max ms | failed |
|---:|---|---:|---:|---:|---:|---:|---:|---:|
| 1 | **all** | 29 | 0.5 | 130 | 200 | 270 | 270 | 0 (0.0%) |
| 1 | / page with query | 4 | 0.1 | 180 | 200 | 200 | 201 | 0 (0.0%) |
| 1 | / page, no query | 1 | 0.0 | 270 | 270 | 270 | 270 | 0 (0.0%) |
| 1 | /api/search filters only (words) | 4 | 0.1 | 92 | 100 | 100 | 101 | 0 (0.0%) |
| 1 | /api/search hybrid | 14 | 0.2 | 130 | 140 | 140 | 144 | 0 (0.0%) |
| 1 | /api/search hybrid + filters | 4 | 0.1 | 110 | 130 | 130 | 127 | 0 (0.0%) |
| 1 | /health | 2 | 0.0 | 53 | 53 | 53 | 53 | 0 (0.0%) |
| 10 | **all** | 281 | 4.7 | 130 | 230 | 410 | 445 | 0 (0.0%) |
| 10 | / page with query | 41 | 0.7 | 160 | 320 | 410 | 414 | 0 (0.0%) |
| 10 | / page, no query | 22 | 0.4 | 130 | 220 | 230 | 235 | 0 (0.0%) |
| 10 | /api/search filters only (words) | 45 | 0.8 | 100 | 230 | 320 | 321 | 0 (0.0%) |
| 10 | /api/search hybrid | 101 | 1.7 | 130 | 210 | 410 | 445 | 0 (0.0%) |
| 10 | /api/search hybrid + filters | 59 | 1.0 | 120 | 250 | 340 | 338 | 0 (0.0%) |
| 10 | /health | 13 | 0.2 | 53 | 91 | 91 | 91 | 0 (0.0%) |
| 25 | **all** | 666 | 11.1 | 220 | 540 | 720 | 774 | 0 (0.0%) |
| 25 | / page with query | 96 | 1.6 | 300 | 680 | 760 | 764 | 0 (0.0%) |
| 25 | / page, no query | 49 | 0.8 | 220 | 510 | 720 | 722 | 0 (0.0%) |
| 25 | /api/search filters only (words) | 87 | 1.4 | 170 | 410 | 600 | 604 | 0 (0.0%) |
| 25 | /api/search hybrid | 263 | 4.4 | 250 | 580 | 720 | 774 | 0 (0.0%) |
| 25 | /api/search hybrid + filters | 128 | 2.1 | 180 | 450 | 580 | 708 | 0 (0.0%) |
| 25 | /health | 43 | 0.7 | 68 | 280 | 380 | 382 | 0 (0.0%) |
| 50 | **all** | 826 | 13.7 | 1700 | 2000 | 2200 | 2379 | 0 (0.0%) |
| 50 | / page with query | 98 | 1.6 | 1700 | 2100 | 2100 | 2137 | 0 (0.0%) |
| 50 | / page, no query | 57 | 0.9 | 1700 | 2000 | 2300 | 2292 | 0 (0.0%) |
| 50 | /api/search filters only (words) | 119 | 2.0 | 1600 | 2000 | 2200 | 2307 | 0 (0.0%) |
| 50 | /api/search hybrid | 329 | 5.5 | 1700 | 2000 | 2200 | 2255 | 0 (0.0%) |
| 50 | /api/search hybrid + filters | 175 | 2.9 | 1600 | 2000 | 2200 | 2379 | 0 (0.0%) |
| 50 | /health | 48 | 0.8 | 1400 | 1800 | 2100 | 2076 | 0 (0.0%) |

| Users | Container | Memory max (MiB) | Memory limit | CPU avg | CPU max |
|---:|---|---:|---:|---:|---:|
| 1 | jobfacts-prod-app-1 | 92 | 256MiB | 1% | 4% |
| 1 | jobfacts-prod-caddy-1 | 16 | 96MiB | 0% | 0% |
| 1 | jobfacts-prod-db-1 | 96 | 384MiB | 8% | 21% |
| 10 | jobfacts-prod-app-1 | 101 | 256MiB | 5% | 15% |
| 10 | jobfacts-prod-caddy-1 | 21 | 96MiB | 1% | 1% |
| 10 | jobfacts-prod-db-1 | 113 | 384MiB | 39% | 84% |
| 25 | jobfacts-prod-app-1 | 113 | 256MiB | 23% | 38% |
| 25 | jobfacts-prod-caddy-1 | 25 | 96MiB | 2% | 2% |
| 25 | jobfacts-prod-db-1 | 128 | 384MiB | 127% | 160% |
| 50 | jobfacts-prod-app-1 | 122 | 256MiB | 28% | 53% |
| 50 | jobfacts-prod-caddy-1 | 30 | 96MiB | 2% | 2% |
| 50 | jobfacts-prod-db-1 | 133 | 384MiB | 157% | 178% |
