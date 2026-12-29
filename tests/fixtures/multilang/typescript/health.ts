import { StatusClient } from './status';

export interface HealthCheck { check(): boolean }
export class HealthService implements HealthCheck {
  private client = new StatusClient();
  check(): boolean { return this.client.isReady(); }
}
