package shop;

import org.springframework.boot.context.properties.ConfigurationProperties;

@ConfigurationProperties("receipts")
public record ReceiptProperties(boolean enabled, String sender, int maxAttempts) {
}
