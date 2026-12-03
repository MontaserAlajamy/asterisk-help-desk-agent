// Copy to phone-config.js (git-ignored, same folder) to switch on the "Call the agent" button. Without it the page says
// "phone line not configured". Demo only: a SIP password in a page is readable by anyone who can open it; a public
// deployment must hand out short-lived WebRTC credentials per visitor.
window.PHONE_CONFIG = {
  wss: "wss://localhost:8089/ws",   // Asterisk WSS (the certificate must be trusted by the browser)
  domain: "localhost",              // SIP domain: the call goes to sip:<extension>@<domain>
  user: "3001",                     // WebRTC account (asterisk/README.md)
  password: "change-me-webrtc",     // SIP_PASS_WEBRTC from asterisk/.env
  extension: "100"                  // the AI support line
};
