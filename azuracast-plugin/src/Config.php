<?php

declare(strict_types=1);

namespace Plugin\Smarteraudiodj;

/** Plugin settings from the AzuraCast container's environment. */
final class Config
{
    public static function env(string $name, string $default = ''): string
    {
        $value = $_ENV[$name] ?? $_SERVER[$name] ?? getenv($name);
        return ($value === false || $value === null || $value === '') ? $default : (string) $value;
    }

    public static function appliesTo(string $shortName): bool
    {
        $only = array_filter(array_map('trim', explode(',', self::env('SMARTER_STATIONS'))));
        return $only === [] || in_array($shortName, $only, true);
    }

    public static function apiUrl(): string
    {
        return rtrim(self::env('SMARTER_API_URL'), '/');
    }

    public static function apiToken(): string
    {
        return self::env('SMARTER_API_TOKEN');
    }
}
