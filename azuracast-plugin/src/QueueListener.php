<?php

declare(strict_types=1);

namespace Plugin\Smarteraudiodj;

use App\Entity\StationMedia;
use App\Entity\StationQueue;
use App\Event\Radio\BuildQueue;
use Doctrine\ORM\EntityManagerInterface;
use Psr\Log\LoggerInterface;
use Symfony\Component\EventDispatcher\EventSubscriberInterface;

/**
 * Makes AzuraCast's upcoming-song queue mirror SMARTERaudiodj's queue, so
 * "Playing Next" (now-playing API, widgets, webhooks) is the song our engine
 * will really play next, and AzuraCast's fallback AutoDJ would play the same.
 *
 * AzuraCast fills its queue slot by slot, dispatching BuildQueue with the
 * previous slot's song id; we answer each slot with the following song from
 * SMARTERaudiodj. Our engine reports plays with AzuraCast's media id, so
 * AzuraCast marks these queue rows played and the queue advances.
 */
final class QueueListener implements EventSubscriberInterface
{
    /** @var array{at: float, rows: array}|null */
    private static ?array $cache = null;

    public function __construct(
        private readonly EntityManagerInterface $em,
        private readonly LoggerInterface $logger,
    ) {
    }

    public static function getSubscribedEvents(): array
    {
        // Before AzuraCast's own requests (5) and rotation (0).
        return [BuildQueue::class => [['provideNextSong', 10]]];
    }

    public function provideNextSong(BuildQueue $event): void
    {
        $station = $event->getStation();
        if (!Config::appliesTo($station->short_name) || Config::apiUrl() === '') {
            return;
        }
        $rows = $this->upcoming();
        if ($rows === []) {
            return; // Unreachable or empty: let AzuraCast decide.
        }

        // rows[0] is on air; find the slot after the previous queued song.
        $index = 1;
        $last = $event->getLastPlayedSongId();
        if ($last !== null) {
            foreach ($rows as $i => $row) {
                if (($row['song_id'] ?? '') === $last) {
                    $index = $i + 1;
                    break;
                }
            }
        }
        $row = $rows[$index] ?? null;
        if ($row === null || empty($row['media_id'])) {
            return;
        }
        $media = $this->em->find(StationMedia::class, (int) $row['media_id']);
        if (!$media instanceof StationMedia || $media->storage_location->id !== $station->media_storage_location->id) {
            return;
        }
        if ($event->setNextSongs(StationQueue::fromMedia($station, $media))) {
            $this->logger->info('SMARTERaudiodj supplied the next song.', ['media_id' => $row['media_id']]);
        }
    }

    /** Current + upcoming songs from SMARTERaudiodj, cached briefly. */
    private function upcoming(): array
    {
        $now = microtime(true);
        if (self::$cache !== null && $now - self::$cache['at'] < 5) {
            return self::$cache['rows'];
        }
        $context = stream_context_create(['http' => [
            'method' => 'GET',
            'timeout' => 2,
            'ignore_errors' => true,
            'header' => 'X-Playout-Token: ' . Config::apiToken() . "\r\nAccept: application/json\r\n",
        ]]);
        $body = @file_get_contents(Config::apiUrl() . '/api/playout/upcoming/', false, $context);
        $data = is_string($body) ? json_decode($body, true) : null;
        $rows = is_array($data['songs'] ?? null) ? $data['songs'] : [];
        if ($rows === [] && $body === false) {
            $this->logger->warning('SMARTERaudiodj could not be reached for the next song.');
        }
        self::$cache = ['at' => $now, 'rows' => $rows];
        return $rows;
    }
}
