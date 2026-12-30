# Cost estimate of the Google Cloud version

**Date:** 2026-12-24. Region `us-central1`, public on-demand prices, USD, 730 hours a month, without taxes. **Every figure is an estimate: nothing is deployed on Google Cloud.**

**Answer:** in `dev`, idle all day, the calculator costs about **0.89 USD a day (27 a month)**. With the platform that it needs, about **2.5 a day with the free credit of GKE and 4.9 without it**. The ceiling of 10 USD a day for both holds. In `prod` the database is the largest cost: about 107 a month without traffic. `prod` has no ceiling yet.

The credit is 74.40 USD a month **per billing account**: it pays the fee of one cluster.

## Calculator in `dev`, idle, 24 hours a day

| Item | USD/month | USD/day |
|---|---|---|
| Pods: 6, 0.5 vCPU and 0.75 GiB in total | 19.55 | 0.64 |
| Metrics (volume assumed) | 4.73 | 0.16 |
| Images: 10 new scans a month, 2 GB | 2.75 | 0.09 |
| Key; Firestore, queue, secret and logs stay inside the free quotas | 0.06 | 0.00 |
| **Calculator** | **27.09** | **0.89** |

**In use:** a file of 5 MB (137,000 rows) costs about 0.12 USD in `dev`, one Firestore write per row. A bad day of calculator and platform (no credit, every service with 2 replicas, 10 files) costs about 6.8 USD.

## Compared with AWS, `dev`

Both sides are estimates.

| USD a day | AWS (DynamoDB) | Google, with the credit | Google, without the credit |
|---|---|---|---|
| Platform | 5.75 | 1.58 | 3.98 |
| Calculator | 1.45 | 0.89 | 0.89 |
| **Total** | **7.20** | **2.47** | **4.87** |
| A file of 5 MB | 0.38 to 0.57 | 0.11 to 0.12 | the same |

- **The calculator itself costs about the same.** On AWS its figure includes its load balancer; on Google the entrance is shared and counts as platform. With the same split, Google is about 1.49.
- The difference is in the platform: Google does not bill the machines of the system parts, and gives the credit.
- They are not equal conditions. AWS stops its NAT at night and Google does not. The AWS calculator includes about 0.48 a day of use, and the Google figure is idle.

## Three scenarios, USD a month, one environment each

The first two columns are `dev` and `prod` as designed.

| | Proof of concept | Small company | Large company |
|---|---|---|---|
| Shape | `dev`, Firestore | `prod`, Cloud SQL | `prod`, enlarged, Cloud SQL |
| Users / requests a month | 5 / 10,000 | 100 / 3 million | 10,000 / 300 million |
| Files of 5 MB a month | 1 | 20 | 500 |
| Calculator pods | 20 | 37 | 399 |
| Database | 0 | 120 | 1,019 |
| **Pods and database of the calculator** | **20** | **157** | **1,418** |
| Load balancer and data out | 18 | 19 | 97 |
| Request limits and filters (Cloud Armor) | 0 | 12 | 235 |
| NAT | 6 | 9 | 14 |
| Logs | 0 | 1 | 287 |
| Metrics, images, keys, storage | 11 | 19 | 30 |
| Argo CD pods | 20 | 20 | 20 |
| **Total with the credit, platform included** | **75** | **236** | **2,101** |
| **Total without the credit** | **148** | **309** | **2,174** |

- Rows are rounded, so a sum can differ by 1.
- Cloud SQL has two zones. A file has no cost per row in PostgreSQL.
- The large scenario is +-40 %, and the present design does not reach it: at most 4 replicas per service and 60 database connections. Its sizes are assumptions, not load tests.
- **`prod` against AWS:** there is no AWS figure to compare with. `prod` has never been deployed on AWS, and its estimate is not published here.

## Options to save in `dev`

Neither is on. The amounts are maximums.

| Option | USD/month | What is lost |
|---|---|---|
| Spot machines for the calculator | 13.27 | Short outages |
| Remove `dev` when nobody uses it ([runbook](runbook-gcp.md#7-remove-dev)) | almost everything | Time to build it again, not measured |

After a removal, the key (about 0.06 a month) and the storage of the history remain.

## Prices

Public price pages, 2026-12-24. The values were not confirmed one by one on each page: check them before a decision. Path after `https://cloud.google.com`.

| Price | Value | Page |
|---|---|---|
| Autopilot pod | vCPU 0.0445/h; GiB 0.0049225/h; disk GiB 0.0001389/h | /kubernetes-engine/pricing |
| Same, Spot | vCPU 0.0133/h; GiB 0.0014767/h | same |
| Cluster fee; credit | 0.10/h; 74.40/month | same |
| Cloud SQL Enterprise, two zones | vCPU 0.0826/h; GiB 0.014/h; SSD 0.000465753/GiB-h; backup 0.000109589/GiB-h | /sql/pricing |
| Firestore | Writes 0.09 per 100,000; 20,000 a day free | /firestore/pricing |
| Pub/Sub | 10 GiB free, then 40/TiB | /pubsub/pricing |
| Images | 0.000136986/GiB-h after 0.5 GiB; 0.26 per scanned image | /artifact-registry/pricing, /artifact-analysis/pricing |
| Logs; metrics | 0.50/GiB after 50 GiB; 0.06 per million samples | /products/observability/pricing |
| Keys; secrets | 0.000082192/h per version; 6 versions free | /kms/pricing, /secret-manager/pricing |
| Files | 0.000027397/GiB-h | /storage/pricing |
| Load balancer | 0.025/h up to 5 rules; 0.008/GiB in and out | /load-balancing/pricing |
| Data out, North America | 0.12/GiB after 1 GiB, up to 1 TiB | /vpc/network-pricing |
| NAT | 0.0014/h per machine; 0.045/GiB; address 0.005/h | /nat/pricing |
| Cloud Armor | Policy 0.006849315/h; rule 0.001369863/h; 0.75 per million requests | /armor/pricing |

## Not verified

- Price of the Arm pods: the general rate is used. If the published Arm rate applies, they cost 3.79 USD a month less.
- Volume of the metrics, and the region of the Firestore prices, to be confirmed on the price page.
- Sizes of pods, logs and data: they come from the design, not from measurements.
- Alerts are free until 2027-09-01 at the earliest, then 0.35 a month per metric reference.
- Not priced: storage of the kept history with its recovery copies, traffic between zones, private DNS zone of the database, Cognito, Route 53, GitHub minutes, support, taxes.
