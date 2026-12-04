/** Test-mode certificate pin (RIFTLAB_TEST_MODE=1 with RIFTLAB_TEST_TRUSTED_CERT=sha256/<base64>).
 *
 * The pin stands in for a certificate authority and nothing else: it makes one self-signed test certificate
 * "trusted", but that certificate must still be within its validity period and must name the host being contacted.
 * Chromium reports "not issued by a trusted authority" ahead of date and name errors for self-signed certificates,
 * so those two checks are done here explicitly. Any other certificate keeps Chromium's own verdict. */

import { X509Certificate } from "node:crypto";
import { isIP } from "node:net";

export type CertificateRequest = { hostname: string; errorCode: number; certificate: { fingerprint: string; data: string } };

/** Chromium net errors, so a refused pinned certificate is diagnosed precisely (expired vs. wrong host). */
const DATE_INVALID = -201, NAME_INVALID = -200, FAILED = -2;

/** Value for Electron's setCertificateVerifyProc callback: 0 accept, a net error to refuse, -3 use Chromium's result. */
export function pinVerdict(request: CertificateRequest, pin: string, now = Date.now()): number {
  if (request.certificate.fingerprint !== pin) return -3;
  if (request.errorCode !== 0 && request.errorCode !== -202) return request.errorCode < 0 ? request.errorCode : FAILED;  // only the missing authority is waived
  try {
    const certificate = new X509Certificate(request.certificate.data);
    if (!(Date.parse(certificate.validFrom) <= now && now <= Date.parse(certificate.validTo))) return DATE_INVALID;
    const host = request.hostname.replace(/^\[|\]$/g, "");
    const named = isIP(host) ? certificate.checkIP(host) !== undefined : certificate.checkHost(host) !== undefined;
    return named ? 0 : NAME_INVALID;
  } catch {
    return FAILED;
  }
}
