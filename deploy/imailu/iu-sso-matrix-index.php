<?php

use RainLoop\Exceptions\ClientException;
use RainLoop\Model\Account;
use RainLoop\Model\AdditionalAccount;
use RainLoop\Model\Identity;
use RainLoop\Model\MainAccount;
use RainLoop\Notifications;
use RainLoop\Utils;
use SnappyMail\SensitiveString;

class IuSsoMatrixPlugin extends \RainLoop\Plugins\AbstractPlugin
{
    const
        NAME        = 'IU SSO Matrix',
        AUTHOR      = 'CorePoint / IU',
        VERSION     = '1.0.0',
        RELEASE     = '2026-12-21',
        REQUIRED    = '3.0.0',
        CATEGORY    = 'Security',
        DESCRIPTION = 'CorePoint I-mail-U single-use SSO bridge & per-user mailbox allowlist enforcement';

    private static bool $bInSsoLogin = false;
    private static ?array $aSessionAllowlist = null;
    private static bool $bAllowlistLoaded = false;

    public function Init(): void
    {
        $this->addHook('filter.http-paths', 'FilterHttpPaths');
        $this->addHook('filter.account', 'FilterAccount');
        $this->addHook('json.before-Login', 'BlockManualLogin');
        $this->addHook('json.before-AccountSetup', 'BlockAccountMutation');
        $this->addHook('json.before-AccountDelete', 'BlockAccountMutation');
        $this->addHook('json.before-AccountImport', 'BlockAccountMutation');
    }

    private function bridgeDir(): string
    {
        return \rtrim(\APP_PRIVATE_DATA, '/') . '/iumail_bridge';
    }

    private function readPolicy(): array
    {
        $aDefault = ['enforce_allowlist' => true, 'block_manual_login' => true];
        $sFile = $this->bridgeDir() . '/policy.json';
        if (!\is_file($sFile)) {
            return $aDefault;
        }
        $aParsed = \json_decode((string) @\file_get_contents($sFile), true);
        if (!\is_array($aParsed)) {
            return $aDefault;
        }
        return \array_merge($aDefault, $aParsed);
    }

    private function renderNotice(string $sTitle, string $sDetail, int $iStatus = 403): never
    {
        \http_response_code($iStatus);
        \header('Content-Type: text/html; charset=utf-8');
        \header('Cache-Control: no-store, no-cache, must-revalidate');
        $sT = \htmlspecialchars($sTitle, ENT_QUOTES, 'UTF-8');
        $sD = \htmlspecialchars($sDetail, ENT_QUOTES, 'UTF-8');
        echo '<!doctype html><html><head><meta charset="utf-8"><title>I-mail-U</title>'
            . '<style>body{background:#020612;color:#e2e8f0;font-family:Inter,system-ui,sans-serif;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0;}'
            . '.card{max-width:520px;background:#071022;border:1px solid rgba(255,26,74,0.45);border-radius:12px;padding:28px 30px;box-shadow:0 0 32px rgba(255,26,74,0.16);}'
            . 'h1{margin:0 0 10px;font-size:18px;letter-spacing:0.6px;}p{margin:0 0 14px;font-size:13.5px;line-height:1.55;color:#cbd5e1;}'
            . '.tag{display:inline-block;padding:3px 9px;border-radius:5px;font-size:11px;font-weight:800;background:rgba(245,158,11,0.15);color:#fbbf24;border:1px solid rgba(245,158,11,0.4);}</style>'
            . '</head><body><div class="card">'
            . '<h1>&#9993; <span style="color:#ff1a4a;font-weight:900;">I-</span><span style="color:#f8fafc;">mail</span><span style="color:#ff1a4a;font-weight:900;">-U</span> &middot; ' . $sT . '</h1>'
            . '<p>' . $sD . '</p>'
            . '<span class="tag">Managed by CorePoint Root Matrix (root_iu)</span>'
            . '</div></body></html>';
        exit;
    }

    private function safeUserKey(string $sUsername): string
    {
        return \preg_replace('/[^a-zA-Z0-9._-]/', '_', $sUsername) ?: 'unknown';
    }

    private function getSessionMetaFile(string $sSessionToken): string
    {
        return $this->bridgeDir() . '/sess_' . \hash('sha256', $sSessionToken) . '.json';
    }

    private function pruneOldSessionFiles(): void
    {
        $iNow = \time();
        $aFiles = @\glob($this->bridgeDir() . '/sess_*.json') ?: [];
        foreach ($aFiles as $sF) {
            if ($iNow - (int) @\filemtime($sF) > 86400 * 7) {
                @\unlink($sF);
            }
        }
    }

    private function syncIdentity(\RainLoop\Actions $oActions, Account $oAccount, string $sEmail, string $sName, string $sSigHtml): void
    {
        try {
            $oProvider = $oActions->IdentitiesProvider();
            $aExisting = $oProvider->GetIdentities($oAccount, true);
            $oPrimary = null;
            foreach ($aExisting as $oCandidate) {
                if ($oCandidate instanceof Identity && $oCandidate->IsAccountIdentities()) {
                    $oPrimary = $oCandidate;
                    break;
                }
            }
            $aPayload = $oPrimary ? $oPrimary->ToSimpleJSON() : [];
            $aPayload['Id'] = '';
            $aPayload['Email'] = $sEmail;
            if ($sName !== '') {
                $aPayload['Name'] = $sName;
            }
            if ($sSigHtml !== '') {
                $aPayload['Signature'] = $sSigHtml;
                $aPayload['SignatureInsertBefore'] = true;
            }
            $oId = new Identity('', $sEmail);
            if ($oId->FromJSON($aPayload, true)) {
                $oProvider->UpdateIdentity($oAccount, $oId);
            }
        } catch (\Throwable $e) {
            \SnappyMail\Log::warning('IU_SSO', 'Identity sync skipped for ' . $sEmail . ': ' . $e->getMessage());
        }
    }

    private function loadSessionAllowlist(): ?array
    {
        if (self::$bAllowlistLoaded) {
            return self::$aSessionAllowlist;
        }
        self::$bAllowlistLoaded = true;
        $sSessTok = Utils::GetSessionToken(false);
        if (!$sSessTok) {
            return null;
        }
        $sMetaFile = $this->getSessionMetaFile($sSessTok);
        if (!\is_file($sMetaFile)) {
            return null;
        }
        $aMeta = \json_decode((string) @\file_get_contents($sMetaFile), true);
        if (!\is_array($aMeta) || !isset($aMeta['allowed']) || !\is_array($aMeta['allowed'])) {
            return null;
        }
        self::$aSessionAllowlist = \array_values(\array_map('strtolower', $aMeta['allowed']));
        return self::$aSessionAllowlist;
    }

    public function FilterHttpPaths(array &$aPaths): void
    {
        $oActions = \RainLoop\Api::Actions();
        if (!\method_exists($oActions, 'LoginProcess')) {
            return;
        }

        // 1. Handle single-use ?iu_sso=<token> launch from CorePoint CRM
        if (isset($_GET['iu_sso']) && \is_string($_GET['iu_sso'])) {
            $aPaths = [''];
            $sToken = \trim($_GET['iu_sso']);
            if (!\preg_match('/^[A-Za-z0-9_-]{32,128}$/', $sToken)) {
                $this->renderNotice('Invalid Launch Token', 'The I-mail-U launch link format is invalid. Re-open I-mail-U from CorePoint CRM.', 403);
            }

            $sBridge = $this->bridgeDir();
            $sFile = $sBridge . '/sso_' . \hash('sha256', $sToken) . '.json';
            $sClaimed = $sFile . '.claimed.' . \getmypid();
            if (!\is_file($sFile) || !@\rename($sFile, $sClaimed)) {
                $this->renderNotice('Link Expired', 'This I-mail-U launch link expired or was already redeemed. Click I-mail-U in CorePoint CRM to launch again.', 403);
            }

            $sRaw = (string) @\file_get_contents($sClaimed);
            @\unlink($sClaimed);
            $aData = \json_decode($sRaw, true);
            if (!\is_array($aData) || (int) ($aData['expires_at'] ?? 0) < \time()) {
                $this->renderNotice('Link Expired', 'This I-mail-U launch token expired before redemption. Click I-mail-U in CorePoint CRM again.', 403);
            }

            $aMailboxes = $aData['mailboxes'] ?? [];
            if (!\is_array($aMailboxes) || !\count($aMailboxes)) {
                $this->renderNotice('No Mailboxes Ready', 'No mailboxes with saved passwords are available for this user. Contact root_iu.', 403);
            }

            $sPrimary = \strtolower(\trim((string) ($aData['primary'] ?? '')));
            $aPrimaryRec = null;
            $aAllowed = [];
            foreach ($aMailboxes as $aRec) {
                $sEm = \strtolower(\trim((string) ($aRec['email'] ?? '')));
                $sPw = (string) ($aRec['password'] ?? '');
                if (!$sEm || !$sPw) {
                    continue;
                }
                $aAllowed[] = $sEm;
                if ($sEm === $sPrimary) {
                    $aPrimaryRec = $aRec;
                }
            }
            if (!$aPrimaryRec) {
                $aPrimaryRec = $aMailboxes[0];
                $sPrimary = \strtolower(\trim((string) ($aPrimaryRec['email'] ?? '')));
            }
            $aAllowed = \array_values(\array_unique($aAllowed));

            self::$bInSsoLogin = true;
            try {
                // Wipe any prior session cookie metadata before issuing a fresh session
                $sOldSess = Utils::GetSessionToken(false);
                if ($sOldSess) {
                    @\unlink($this->getSessionMetaFile($sOldSess));
                }
                $oActions->Logout(true);
                unset($_COOKIE[Utils::SESSION_TOKEN]);

                /** @var MainAccount $oMainAccount */
                $oMainAccount = $oActions->LoginProcess(
                    $sPrimary,
                    new SensitiveString((string) $aPrimaryRec['password']),
                    true
                );

                $this->syncIdentity(
                    $oActions,
                    $oMainAccount,
                    $sPrimary,
                    (string) ($aPrimaryRec['display_name'] ?? ''),
                    (string) ($aPrimaryRec['signature_html'] ?? '')
                );

                // Attach all remaining assigned mailboxes without triggering extra IMAP logins
                $aAdditional = [];
                foreach ($aMailboxes as $aRec) {
                    $sEm = \strtolower(\trim((string) ($aRec['email'] ?? '')));
                    $sPw = (string) ($aRec['password'] ?? '');
                    if (!$sEm || !$sPw || $sEm === $sPrimary) {
                        continue;
                    }
                    $oDom = $oActions->DomainProvider()->getByEmailAddress($sEm);
                    if (!$oDom) {
                        continue;
                    }
                    $oAdd = new AdditionalAccount();
                    $oAdd->setCredentials(
                        $oDom,
                        $sEm,
                        $oDom->ImapSettings()->fixUsername($sEm),
                        new SensitiveString($sPw),
                        $oDom->SmtpSettings()->fixUsername($sEm)
                    );
                    $aTok = $oAdd->asTokenArray($oMainAccount);
                    $aTok['name'] = (string) ($aRec['display_name'] ?? '');
                    $aAdditional[$sEm] = $aTok;
                    $this->syncIdentity(
                        $oActions,
                        $oAdd,
                        $sEm,
                        (string) ($aRec['display_name'] ?? ''),
                        (string) ($aRec['signature_html'] ?? '')
                    );
                }

                $oActions->SetAccounts($oMainAccount, $aAdditional);

                // Store server-side session allowlist for revocation & FilterAccount checks
                $sNewSess = Utils::GetSessionToken(false);
                if ($sNewSess) {
                    $aMeta = [
                        'crm_username' => (string) ($aData['crm_username'] ?? ''),
                        'allowed' => $aAllowed,
                        'enforce_allowlist' => (bool) ($aData['enforce_allowlist'] ?? true),
                        'issued_at' => \time(),
                    ];
                    @\file_put_contents($this->getSessionMetaFile($sNewSess), \json_encode($aMeta), LOCK_EX);
                    @\chmod($this->getSessionMetaFile($sNewSess), 0640);
                }
                $this->pruneOldSessionFiles();
            } catch (\Throwable $e) {
                \SnappyMail\Log::warning('IU_SSO', 'SSO login failed for ' . $sPrimary . ': ' . $e->getMessage());
                $sHint = \str_contains($e->getMessage(), 'CryptKey')
                    ? 'Primary mailbox password changed after initial login; ask root_iu to reset SnappyMail cryptkey for ' . $sPrimary . '.'
                    : 'Mail server login failed for ' . $sPrimary . '. Confirm the saved password using Test IMAP in root_iu.';
                $this->renderNotice('Sign-In Failed', $sHint, 401);
            } finally {
                self::$bInSsoLogin = false;
            }

            \header('Cache-Control: no-store, no-cache, must-revalidate');
            \header('Location: /mail/', true, 302);
            exit;
        }

        // 2. Enforce CRM logout revocation on active sessions
        $sSessTok = Utils::GetSessionToken(false);
        if ($sSessTok) {
            $sMetaFile = $this->getSessionMetaFile($sSessTok);
            if (\is_file($sMetaFile)) {
                $aMeta = \json_decode((string) @\file_get_contents($sMetaFile), true);
                if (\is_array($aMeta) && !empty($aMeta['crm_username'])) {
                    $sRevFile = $this->bridgeDir() . '/revoke_' . $this->safeUserKey((string) $aMeta['crm_username']) . '.json';
                    if (\is_file($sRevFile)) {
                        $aRev = \json_decode((string) @\file_get_contents($sRevFile), true);
                        if (\is_array($aRev) && (int) ($aRev['revoked_at'] ?? 0) >= (int) ($aMeta['issued_at'] ?? 0)) {
                            @\unlink($sMetaFile);
                            $oActions->Logout(true);
                            \SnappyMail\Cookies::clear(Utils::SESSION_TOKEN);
                            self::$aSessionAllowlist = [];
                            self::$bAllowlistLoaded = true;
                        }
                    }
                }
            }
        }
    }

    public function FilterAccount(Account $oAccount): void
    {
        if (self::$bInSsoLogin) {
            return;
        }
        $aPolicy = $this->readPolicy();
        if (empty($aPolicy['enforce_allowlist'])) {
            return;
        }
        $aAllow = $this->loadSessionAllowlist();
        if ($aAllow === null) {
            return;
        }
        if (!\in_array(\strtolower($oAccount->Email()), $aAllow, true)) {
            throw new ClientException(Notifications::AccountFilterError, null, 'Mailbox not assigned in root_iu matrix.');
        }
    }

    public function BlockManualLogin(): void
    {
        if (self::$bInSsoLogin) {
            return;
        }
        $aPolicy = $this->readPolicy();
        if (!empty($aPolicy['block_manual_login'])) {
            throw new ClientException(Notifications::AuthError, null, 'Please open I-mail-U from inside CorePoint CRM.');
        }
    }

    public function BlockAccountMutation(): void
    {
        if (self::$bInSsoLogin) {
            return;
        }
        $aPolicy = $this->readPolicy();
        if (!empty($aPolicy['enforce_allowlist'])) {
            throw new ClientException(Notifications::AccountFilterError, null, 'Mailboxes are managed centrally in root_iu.');
        }
    }
}
