# Security Policy

## Reporting a vulnerability

Do not open a public issue for a vulnerability that could expose credentials, bypass live
approval, duplicate orders, or leave an unmatched trading leg. Contact the repository owner
privately and include a minimal reproduction without real account data.

## Credential response

If a Binance API key or enterprise WeChat webhook may have been exposed:

1. Disable or delete the credential immediately.
2. Remove trading and withdrawal permissions while investigating.
3. Rotate the secret and review exchange access logs.
4. Purge the credential from Git history before publishing any replacement.

The project never needs Binance withdrawal permission. Use IP restrictions for live keys.

