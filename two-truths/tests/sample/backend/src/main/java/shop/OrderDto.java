package shop;

import com.fasterxml.jackson.annotation.JsonProperty;
import java.math.BigDecimal;
import java.time.Instant;
import java.util.List;
import lombok.Data;
import org.springframework.lang.Nullable;

@Data
public class OrderDto {
    private long id;
    private String customerName;
    private OrderStatus status;
    private Instant createdAt;
    private BigDecimal total;
    private boolean isGift;
    @Nullable
    private String note;
    @JsonProperty("items")
    private List<LineDto> lines;
}
