"""Engine-independent, credential-safe connection failure explanations."""
from __future__ import annotations


def diagnose_connection_failure(error: Exception) -> str:
    """No passwords, user details, database contents or raw DSNs are returned."""
    seen = set()
    parts = []
    current = error
    for _ in range(4):
        if current is None or id(current) in seen:
            break
        seen.add(id(current))
        parts.append(str(current).casefold())
        current = getattr(current, 'orig', None) or getattr(current, '__cause__', None)
    info = ' '.join(parts)
    if 'no credentials are available in the security package' in info:
        return ('The ODBC TLS/Windows security provider could not acquire credentials for this process. '
                'Check the Windows account running Atlas, its available security credentials, and the '
                'driver encryption/authentication settings. TCP reachability alone does not establish '
                'a database session; TLS and saved credentials were not changed.')
    if any(code in info for code in ('certificate verify failed', 'certificate chain was issued by an authority that is not trusted',
                                     'certificate validation failure', 'hostname mismatch', 'target principal name is incorrect')):
        return ('The database TLS certificate or server identity could not be verified. Check the trusted '
                'certificate chain and the server name in the saved connection. TLS verification was not disabled.')
    if any(code in info for code in ('encryption not supported on the client', 'ssl provider', 'tls handshake')):
        return ('The database driver could not establish the required encrypted connection. Check the installed '
                'ODBC driver and Windows TLS configuration; encryption and saved credentials were not changed.')
    if any(code in info for code in ('cannot generate sspi context', 'sspi context')):
        return ('Windows integrated database authentication could not establish its security context. '
                'Check the Atlas process account, instance identity and service principal configuration; '
                'saved credentials were not changed.')
    if any(code in info for code in ('10061', 'connection refused', 'actively refused', 'econnrefused')):
        return ('Database server refused the connection. Verify the selected host, port, '
                'database service, and TCP/IP configuration; then reconnect.')
    if any(code in info for code in ('timeout', 'timed out', '08001', 'network is unreachable')):
        return ('Database server is unreachable or timed out. Check the network, selected '
                'host/port, firewall, and whether the database instance is running.')
    if any(code in info for code in ('28000', '18456', 'authentication failed', 'access denied',
                                     'password authentication failed', 'login failed')):
        return ('Database login was rejected. Check the authentication mode, account '
                'permissions and saved credentials.')
    if any(code in info for code in ('no module named', 'driver not found', 'data source name not found',
                                     'im002', 'can\'t open lib')):
        return ('The selected database driver is missing or misconfigured. Install the '
                'driver shown in Database Types, then restart Atlas AI.')
    if 'root' in info and ('directory' in info or 'path' in info):
        return ('Local database path is not in an approved directory. Configure '
                'ATLAS_LOCAL_DATABASE_ROOTS and confirm the file exists.')
    return ('Unable to establish this database connection. Confirm its source path, '
            'driver, service, authentication and read permissions, then reconnect.')
