<?php

declare(strict_types=1);

namespace Plugin\Smarteraudiodj;

use App\Controller\SingleActionInterface;
use App\Entity\Station;
use App\Enums\StationPermissions;
use App\Http\Response;
use App\Http\ServerRequest;
use Doctrine\ORM\EntityManagerInterface;
use Psr\Http\Message\ResponseInterface;

/**
 * GET /smarteraudiodj/login - sign in to SMARTERaudiodj with AzuraCast.
 *
 * AzuraCast's own login (and 2FA) runs first (RequireLogin). A user who may
 * manage the station's broadcasting (or an AzuraCast admin) is sent to the
 * SMARTERaudiodj dashboard with a signed, 60-second, single-use ticket in the
 * URL fragment, so it never reaches server logs. The destination is fixed by
 * SMARTER_DASHBOARD_URL, never taken from the request (no open redirect).
 */
final class SsoAction implements SingleActionInterface
{
    public function __construct(private readonly EntityManagerInterface $em)
    {
    }

    public function __invoke(ServerRequest $request, Response $response, array $params): ResponseInterface
    {
        $dashboard = rtrim(Config::env('SMARTER_DASHBOARD_URL'), '/');
        $secret = Config::env('SMARTER_SSO_SECRET');
        if ($dashboard === '' || strlen($secret) < 16) {
            return $this->page($response, 503, 'SMARTERaudiodj sign-in is not configured on this AzuraCast server.');
        }
        $shortName = Config::env('SMARTER_SSO_STATION');
        $station = $shortName !== ''
            ? $this->em->getRepository(Station::class)->findOneBy(['short_name' => $shortName])
            : $this->em->getRepository(Station::class)->findOneBy([], ['id' => 'ASC']);
        if (!$station instanceof Station) {
            return $this->page($response, 503, 'The SMARTERaudiodj station was not found in AzuraCast.');
        }
        $user = $request->getUser();
        if (!$request->getAcl()->userAllowed(StationPermissions::Broadcasting, $user, $station)) {
            return $this->page($response, 403, "Your AzuraCast account can't manage {$station->name}'s broadcasting, which SMARTERaudiodj needs. Ask an AzuraCast administrator for access.");
        }
        $payload = [
            'sub' => $user->id,
            'email' => $user->email,
            'name' => $user->name ?? '',
            'station' => $station->short_name,
            'exp' => time() + 60,
            'nonce' => bin2hex(random_bytes(16)),
        ];
        $body = self::b64(json_encode($payload, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE));
        $signature = self::b64(hash_hmac('sha256', $body, $secret, true));
        return $response->withRedirect($dashboard . '/auth/callback#ticket=' . $body . '.' . $signature);
    }

    private static function b64(string $raw): string
    {
        return rtrim(strtr(base64_encode($raw), '+/', '-_'), '=');
    }

    private function page(Response $response, int $status, string $message): ResponseInterface
    {
        $response->getBody()->write('<!doctype html><meta charset="utf-8"><title>SMARTERaudiodj</title>'
            . '<body style="font-family:system-ui;background:#080b10;color:#e8edf5;display:grid;place-items:center;height:100vh;margin:0">'
            . '<div style="max-width:28rem;padding:2rem"><h1 style="font-size:1.2rem">SMARTERaudiodj</h1><p>'
            . htmlspecialchars($message, ENT_QUOTES) . '</p></div></body>');
        return $response->withStatus($status)->withHeader('Content-Type', 'text/html; charset=utf-8');
    }
}
