using System;

namespace Fixture.Health;
public interface IHealthCheck { bool Check(); }
public class HealthService : IHealthCheck {
    private StatusClient client = new StatusClient();
    public bool Check() { return client.IsReady(); }
}
