package fixture.health;

public class HealthService {
    private final StatusClient client;
    public HealthService(StatusClient client) { this.client = client; }
    public boolean check() { return client.isReady(); }
}
