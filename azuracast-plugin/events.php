<?php

/**
 * SMARTERaudiodj AzuraCast plugin.
 *
 * Makes the SMARTERaudiodj engine the station's AutoDJ:
 *
 *   AzuraCast playlists -> radio            (priority 30, AzuraCast)
 *   crossfade/amplify  -> radio             (priority 25, AzuraCast)
 *   THIS PLUGIN        -> radio = fallback([smarteraudiodj, radio])   (priority 22)
 *   live DJs           -> fallback([live, radio])                     (priority 20, AzuraCast)
 *   fallback file, metadata feedback, outputs                         (priority <= 10)
 *
 * The engine connects to an internal Liquidsoap harbor (not published on the
 * host) and streams chained Ogg/Vorbis at maximum quality. Because it replaces `radio` before the
 * live-DJ step, AzuraCast treats it as AutoDJ: a presenter who connects takes
 * over, and the engine resumes when they leave. If the engine is not
 * connected, AzuraCast's own playlists play instead.
 *
 * It also mirrors SMARTERaudiodj's queue into AzuraCast's upcoming queue
 * (src/QueueListener.php), so AzuraCast's "Playing Next" is accurate.
 *
 * And it adds /smarteraudiodj/login (src/SsoAction.php): sign in to the
 * SMARTERaudiodj dashboard with an AzuraCast account.
 *
 * Configuration (environment of the AzuraCast container):
 *   SMARTER_DASHBOARD_URL  where sign-in sends the user (http://localhost:3000)
 *   SMARTER_SSO_SECRET     shared with the SMARTERaudiodj backend (signs tickets)
 *   SMARTER_SSO_STATION    station short name users need broadcasting rights on
 *   SMARTER_API_URL        SMARTERaudiodj backend (e.g. http://backend:8000)
 *   SMARTER_API_TOKEN      the playout token (LIQUIDSOAP_CALLBACK_TOKEN)
 *   SMARTER_FEED_PASSWORD  required; the engine's source password
 *   SMARTER_FEED_PORT      harbor port inside the container (default 8095)
 *   SMARTER_FEED_MOUNT     harbor mount (default "smarteraudiodj")
 *   SMARTER_STATIONS       comma-separated station short names to take over
 *                          (default: all stations)
 */

declare(strict_types=1);

use App\CallableEventDispatcherInterface;
use App\Event\Radio\WriteLiquidsoapConfiguration;

require_once __DIR__ . '/src/Config.php';
require_once __DIR__ . '/src/QueueListener.php';
require_once __DIR__ . '/src/SsoAction.php';

return function (CallableEventDispatcherInterface $dispatcher): void {
    // Sign in to SMARTERaudiodj with an AzuraCast account.
    $dispatcher->addListener(\App\Event\BuildRoutes::class, function (\App\Event\BuildRoutes $event): void {
        $event->getApp()->get('/smarteraudiodj/login', \Plugin\Smarteraudiodj\SsoAction::class)
            ->setName('smarteraudiodj:login')
            ->add(\App\Middleware\RequireLogin::class)
            ->add(\App\Middleware\Auth\StandardAuth::class)
            ->add(\App\Middleware\InjectSession::class);
    });

    // "Playing Next" in AzuraCast = SMARTERaudiodj's real next song.
    $dispatcher->addServiceSubscriber(\Plugin\Smarteraudiodj\QueueListener::class);

    $dispatcher->addListener(
        WriteLiquidsoapConfiguration::class,
        function (WriteLiquidsoapConfiguration $event): void {
            $env = static fn (string $name, string $default = ''): string =>
                (string) ($_ENV[$name] ?? $_SERVER[$name] ?? getenv($name) ?: $default);

            $password = $env('SMARTER_FEED_PASSWORD');
            if ($password === '') {
                return; // Not configured: leave AzuraCast's AutoDJ untouched.
            }

            $station = $event->getStation();
            $only = array_filter(array_map('trim', explode(',', $env('SMARTER_STATIONS'))));
            if ($only !== [] && !in_array($station->short_name, $only, true)) {
                return;
            }

            $port = (int) $env('SMARTER_FEED_PORT', '8095');
            $mount = preg_replace('/[^A-Za-z0-9_-]/', '', $env('SMARTER_FEED_MOUNT', 'smarteraudiodj'));
            $quotedPassword = json_encode($password, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE);

            $event->appendBlock(
                <<<LIQ
                # --- SMARTERaudiodj AutoDJ (plugin) ---
                # The SMARTERaudiodj engine streams here; it is preferred over
                # AzuraCast's own playlists, which remain the automatic fallback.
                smarteraudiodj_feed = input.harbor(
                    id="smarteraudiodj_feed",
                    port={$port},
                    password={$quotedPassword},
                    buffer=2.,
                    max=10.,
                    "{$mount}"
                )
                radio = fallback(
                    id="smarteraudiodj_autodj",
                    track_sensitive=false,
                    [smarteraudiodj_feed, radio]
                )
                # --- end SMARTERaudiodj ---
                LIQ
            );
        },
        22
    );
};
