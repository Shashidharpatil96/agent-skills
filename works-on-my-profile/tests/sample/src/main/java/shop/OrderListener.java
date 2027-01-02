package shop;

import org.springframework.kafka.annotation.KafkaListener;
import org.springframework.stereotype.Component;

@Component
public class OrderListener {

    @KafkaListener(topics = "${orders.topic}", groupId = "${spring.application.name}")
    public void onOrder(String message) {
    }
}
