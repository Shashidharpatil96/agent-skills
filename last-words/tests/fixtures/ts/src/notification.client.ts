import type { Logger } from 'pino';
import type { Refund } from './refund.service.ts';

export class NotificationClient {
  async refunded(refund: Refund, logger: Logger): Promise<void> {
    const largest = refund.lines.find((line) => line.paise > 0)!;
    logger.info(`Told customer about ${refund.id}, largest item ${largest.sku}`);
  }
}
