# ADR-011: VPC Lambdas reach the internet through one NAT gateway

**Status:** Accepted (2026-11-29, owner choice of option (a) in the runbook's "Open infrastructure decisions" #1,
taken while building platform admin audit Phase 3).
**Supersedes:** the "no NAT in v1" decision in `system_design_logistics_management.md` §4.1 and
`04a_terraform_networking_database.md`.
**Related:** `infrastructure/aws/modules/networking/main.tf`, `infrastructure/aws/modules/lambda/main.tf`,
`docs/runbook.md`, `04e_terraform_lambda_monitoring.md`.

## Context

The v1 design kept the VPC without a NAT gateway to save about USD 32 a month. AWS services were reached through VPC
endpoints, and the notification consumers ran outside the VPC on the assumption that they never touch the database.
Three things made that untrue:

* Since migration 027 the notification consumers write `notification_log` and meter usage. Outside the VPC each of those
  writes failed after a 5-second connect timeout. Messages were sent but never logged, and usage was never metered.
* VPC Lambdas call public APIs: Paystack (initialise and verify a payment, test a tenant's key) and Bybit (FX rate).
  With no route out, online payment could not work and the FX rate fell back to the stored value.
* The platform console needs delivery numbers from `notification_log`, cloud metrics from CloudWatch, and a gateway
  test that really sends (platform audit C-18, C-19, C-20).

The runbook offered three options: (a) a NAT gateway with the consumers moved into the VPC; (b) consumers outside the VPC
handing their database writes to a queue drained by a VPC Lambda; (c) a small egress-proxy Lambda for Paystack and Bybit.

## Decision

* **One NAT gateway** in the first public subnet, with an Elastic IP, and a `0.0.0.0/0` route to it from the private
  route table. The S3 gateway endpoint and the interface endpoints stay, so AWS traffic does not pay NAT data charges.
* **The three notification consumers move into the VPC**, with the same subnets, security group and database policy as
  the other VPC Lambdas. They reach Africa's Talking, Meta and SES through the NAT gateway.
* **Partial batch failures are reported.** The SQS mappings for the notification and metering consumers set
  `ReportBatchItemFailures`. Their handlers already returned `batchItemFailures`, but without the setting Lambda ignored
  the list and deleted every message in the batch, failed ones included. The notification mappings keep `batch_size = 1`,
  because a batch of slow provider calls could pass the 60-second timeout and cause messages to be sent twice.

## Consequences

* About USD 32 a month plus USD 0.045 per GB processed in each AWS environment that runs the stack.
* Delivery logging, metering, Paystack, Bybit and CloudWatch reads work from the VPC.
* Outbound calls leave from one Elastic IP, which can be given to providers that allow-list callers.
* A single NAT gateway is a single-AZ dependency for outbound calls only. If that AZ fails, sends and payment calls fail
  until it recovers, and failed notification messages retry and then land in the dead-letter queue. Inbound API traffic
  and the database are unaffected. Add a gateway per AZ when that risk is worth the cost.
* Moving a function into a VPC changes its cold start. Lambda's shared ENIs make this small, and the other VPC Lambdas
  already pay it.
* Option (b) was rejected because it adds a queue and a consumer and still leaves Paystack unreachable. Option (c) was
  rejected because it leaves the notification log broken and adds a second proxy hop for every payment call.
