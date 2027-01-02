package shop;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

@Component
public class InventoryClient {

    @Value("${inventory.url}")
    private String url;

    @Value("${inventory.retries}")
    private int retries;
}
