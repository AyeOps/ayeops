# On-call contact method is disabled in GoAlert

GoAlert creates every contact method disabled and enables it once its code is entered. A
notification for a disabled method is dropped with `contact method disabled`, so the method in
the alert's `method` label notifies nobody. The bridge reads the state every 5 minutes.

## What to do

| `method` | Do |
|---|---|
| `Telegram oncall bridge` | nothing pages in Telegram. The bridge verifies this one itself at start: `docker compose restart oncall-bridge`, then `docker compose logs oncall-bridge \| grep oncall-setup` |
| `Email` | open GoAlert, your profile, the method `Email`, and enter the code GoAlert mailed; send a new code from there when it is gone. No email wanted: `email: false` |
| `Voice Twilio` | open GoAlert, your profile, the method `Voice Twilio`, let it call the phone and enter the code you hear. No call, or a call with an error instead of a code: see below |

Twilio fetches what a call says from GoAlert at the address of `oncall.url`, paths
`/api/v2/twilio/call` and `/api/v2/twilio/call/status`. From a machine outside your networks:

```sh
curl -s -o /dev/null -w '%{http_code}\n' -X POST https://oncall.ops.acme.example/api/v2/twilio/call
```

- `400` is right: GoAlert answered and refused a request without Twilio's signature.
- A redirect to the sign-in means the request did not take the callback router: is `twilio: true`
  deployed to the host of the ingress route?
- No answer means the address or its firewall is closed to the internet, and Twilio cannot
  reach it either.

A `400` and still no code: Twilio's debugger names the error; a wrong
`AYE_ONCALL_TWILIO_AUTH_TOKEN` makes GoAlert refuse Twilio's own requests.

The alert clears within 5 minutes after the method is verified.
