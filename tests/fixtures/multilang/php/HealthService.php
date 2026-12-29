<?php
namespace Fixture\Health;

interface HealthCheck { public function check(): bool; }
class HealthService implements HealthCheck {
    private StatusClient $client;
    public function __construct() { $this->client = new StatusClient(); }
    public function check(): bool { return $this->client->isReady(); }
}
