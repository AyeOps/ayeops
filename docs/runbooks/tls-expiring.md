# TLS certificate expires in less than 14 days

The certificate served at the probed URL expires within 14 days; automatic renewal normally happens at 30.
For a URL below an ingress domain it is the certificate Traefik serves, also when the route
redirects to the sign-in.

## What to do

1. Check the renewal logs of whatever issues the certificate (ACME client, CDN, proxy); for
   an ingress route that is Traefik, and an expired `AYE_CLOUDFLARE_DNS_API_TOKEN` is the usual cause.
2. Renew by hand if needed, then confirm the new expiry on the probes dashboard.
