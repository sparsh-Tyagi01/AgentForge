# Node HTTP egress

HTTP node requests default to denied. `AGENTFORGE_HTTP_EGRESS_HOSTS` accepts a JSON map from organization UUID to exact lowercase DNS hostnames. For example:

```json
{"12345678-1234-1234-1234-123456789abc":["reports.example.net"]}
```

Set this on both the API process and the trusted worker process. Compose forwards the setting to both. Reload processes after changing operator rules. The compiler lets a current owner or admin use `http.request@1` only for a hostname listed under the selected tenant. The SDK checks the server-supplied `http.request.read` grant and the tenant allowlist again before DNS or network access. The node has no credential provider, header options or proxy settings.

Only HTTPS GET on port 443 is supported. URLs must have an exact DNS hostname and cannot contain a query, fragment, user info or IP literal. DNS resolution rejects non-public, multicast or reserved answers, including mixed public/private sets. The transport pins a checked public IPv4 address. It verifies TLS against the approved hostname and sends that hostname in the Host header. Redirects are rejected. HTTP transport and workflow outputs exclude cookies, auth headers, proxy settings, provider diagnostics and response metadata. The adapter accepts up to 64 KiB of uncompressed `application/json`. Response JSON is untrusted data and passes through the SDK validation and credential guard. [HTTPX TLS hostname extension](https://www.python-httpx.org/advanced/extensions/#sni_hostname)

The policy permits GET paths on the approved host. Approve only hosts designated for read access and enforce outbound network controls alongside the application policy. Organizations without rules have zero HTTP access. The adapter uses IPv4 and system DNS, with no fallback for IPv6-only destinations. No live provider credentials are required. Tests exercise the real policy and adapter with injectable resolver and HTTP fixtures.

Stage 05 requires no migration. Roll back by deploying the previous application and contract artifacts. Revision `0004_persistence` remains current. Stored graph documents that use Stage 05 node types require a compatible compiler and SDK.
