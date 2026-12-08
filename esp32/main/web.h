/* HTTP server (JSON API and the web page) and mDNS. */
#pragma once

/* Start the HTTP server on port 80 and announce it by mDNS as <hostname>.local. */
void web_start(void);
