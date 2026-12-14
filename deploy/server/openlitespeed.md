# OpenLiteSpeed / CyberPanel

Back up the vhost file first. Add these blocks inside the vhost configuration.
The existing vhost already has a `rewrite { ... }` block with `rules <<<END_rules`. Merge the new rules inside that block, after the existing deny rules. Never add a second rewrite block. Keep the SPA rule unchanged.

```conf
extprocessor madar_ai_api {
    type                    proxy
    address                 127.0.0.1:8000
    maxConns                20
    initTimeout             60
    retryTimeout            0
    respBuffer              0
}

rewrite  {
    enable                  1

    # Block registration, including slash, dot-segment, duplicate-slash,
    # semicolon-parameter, and case variants.
    RewriteCond %{REQUEST_URI} ^/ai-api(?:/+|/\./|/\.\./)*api(?:;[^/]*)?/(?:/+|/\./|/\.\./)*v1(?:;[^/]*)?/(?:/+|/\./|/\.\./)*auth(?:;[^/]*)?/(?:/+|/\./|/\.\./)*register-tenant(?:;[^/]*)?(?:/|$) [NC]
    RewriteRule ^ - [F,L]

    # Keep API documentation private.
    RewriteCond %{REQUEST_URI} ^/ai-api(?:/+|/\./|/\.\./)*(?:docs|openapi\.json|redoc)(?:;[^/]*)?(?:/|$) [NC]
    RewriteRule ^ - [F,L]

    # Strip /ai-api/ before proxying. This rule must run before SPA fallback.
    RewriteRule ^/ai-api/(.*)$ http://madar_ai_api/$1 [P,L]

    # Strip /ocr-app/ before proxying. The proxy context otherwise forwards the full URI.
    RewriteRule ^/ocr-app/(.*)$ http://ocr_app/$1 [P,L]
    RewriteRule ^/ocr-app/?$ http://ocr_app/ [P,L]
}
```

`TRUST_PROXY_HEADERS=true` is correct here: the app receives one trusted local proxy, and its rate limiter uses the right-most address in `X-Forwarded-For`. Do not expose port 8000 publicly.

## OCR app

The owner must create the password file and choose its path. Do not put a password in this document:

```sh
sudo htpasswd -c /path/owned-by-owner/ocr.htpasswd owner
```

Add one realm, proxy, and context block to the vhost. Replace the password-file path with the owner-created path.

```conf
realm ocr_app_realm {
    userDB {
        location /path/owned-by-owner/ocr.htpasswd
    }
}

extprocessor ocr_app {
    type                    proxy
    address                 127.0.0.1:8868
    maxConns                10
    initTimeout             60
    retryTimeout            0
    respBuffer              0
}

context /ocr-app/ {
    type                    proxy
    handler                 ocr_app
    realm                   ocr_app_realm
}
```

The OCR service port is never published beyond loopback. Only the password-protected `/ocr-app/` proxy is public.

Deployment verification required: this rewrite block has not been checked on a live OpenLiteSpeed server. After reload, verify that `/ocr-app/...` reaches the OCR service as `/...`, including the `/ocr-app/` root path.
