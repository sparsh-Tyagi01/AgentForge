# Deployment boundary

AWS infrastructure is outside Stage 01. No Terraform configuration, fake cloud resource, state backend or credentials are shipped. Local reproducibility is owned by root `docker-compose.yml`. Future infrastructure must follow the specification's private workers/databases, scoped IAM, TLS, encrypted storage, secret manager, backup and recovery requirements.
