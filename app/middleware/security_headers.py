from starlette.middleware.base import BaseHTTPMiddleware

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    # The API only returns JSON and PDF, never HTML it renders itself, so nothing may load.
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    # Only takes effect once a request has reached the app over HTTPS (Railway, Render and Vercel
    # terminate TLS in front of it); browsers ignore it over plain HTTP, so always sending it is harmless.
    # Responses hold personal attendance data: never let a browser or shared proxy keep a copy.
    "Cache-Control": "no-store",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=()",
    "Strict-Transport-Security": "max-age=63072000; includeSubDomains",
}


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers[name] = value
        return response
