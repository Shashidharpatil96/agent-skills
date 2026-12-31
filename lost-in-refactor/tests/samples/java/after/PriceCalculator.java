package shop;

import java.math.BigDecimal;
import java.util.List;

public class PriceCalculator {

    public BigDecimal total(List<Item> items, String coupon) {
        BigDecimal sum = BigDecimal.ZERO;
        for (Item item : items) {
            if (item.quantity() <= 0) {
                continue;
            }
            sum = sum.add(item.price().multiply(BigDecimal.valueOf(item.quantity())));
        }
        if ("WELCOME10".equals(coupon) && sum.compareTo(new BigDecimal("100")) > 0) {
            sum = sum.multiply(new BigDecimal("0.90"));
        }
        return sum;
    }
}
