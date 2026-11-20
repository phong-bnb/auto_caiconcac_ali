"""
Module mô phỏng hành vi cử chỉ và động lực học chuyển động của con người (Human Motion Dynamics).
Giúp các thao tác vuốt, chạm, gõ phím không bị máy móc hay đi theo đường thẳng cố định.
"""

import time
import random
import math
from core.session_timer import sleep

def random_delay(delay_range):
    """
    Tạm dừng một khoảng thời gian ngẫu nhiên trong khoảng (min_val, max_val).
    """
    min_val, max_val = delay_range
    sleep_time = random.uniform(min_val, max_val)
    sleep(sleep_time)
    return sleep_time

def generate_bezier_points(start_point, end_point, num_points=15):
    """
    Tạo danh sách các điểm tọa độ theo đường cong Bezier bậc 3 (Cubic Bezier).
    Mô phỏng đường vuốt cong tự nhiên của ngón tay người dùng.
    """
    x0, y0 = start_point
    x3, y3 = end_point
    
    # Tính toán độ lệch ngẫu nhiên cho 2 điểm điều khiển (Control Points)
    dx = x3 - x0
    dy = y3 - y0
    distance = math.hypot(dx, dy)
    
    # Độ cong ngẫu nhiên tỉ lệ với khoảng cách vuốt
    jitter_x = distance * random.uniform(0.05, 0.18) * random.choice([-1, 1])
    jitter_y = distance * random.uniform(0.05, 0.18) * random.choice([-1, 1])
    
    x1 = x0 + dx * 0.25 + jitter_x
    y1 = y0 + dy * 0.25 + jitter_y
    
    x2 = x0 + dx * 0.75 + jitter_x * 0.5
    y2 = y0 + dy * 0.75 + jitter_y * 0.5
    
    points = []
    for i in range(num_points + 1):
        t = i / float(num_points)
        # Công thức Cubic Bezier: B(t) = (1-t)^3*P0 + 3(1-t)^2*t*P1 + 3(1-t)*t^2*P2 + t^3*P3
        xt = (1 - t)**3 * x0 + 3 * (1 - t)**2 * t * x1 + 3 * (1 - t) * t**2 * x2 + t**3 * x3
        yt = (1 - t)**3 * y0 + 3 * (1 - t)**2 * t * y1 + 3 * (1 - t) * t**2 * y2 + t**3 * y3
        points.append((int(xt), int(yt)))
        
    return points

def get_natural_swipe_coords(width=1080, height=2400, direction="up"):
    """
    Tạo tọa độ ngón tay vuốt tự nhiên dựa theo kích thước màn hình.
    direction: 'up' (cuộn xuống dưới), 'down' (cuộn lên trên), 'left' (xem ảnh tiếp), 'right' (quay lại ảnh trước)
    Vùng an toàn tuyệt đối ở giữa màn hình (35% - 66% chiều cao) để tránh hoàn toàn thanh điều hướng Android,
    thanh công cụ trình duyệt bên dưới và thanh thông báo bên trên.
    """
    center_x = width * random.uniform(0.44, 0.56)
    
    if direction == "up":
        # Vuốt từ dưới lên để cuộn trang xuống (vùng an toàn 35% - 65% màn hình)
        start_y = height * random.uniform(0.60, 0.65)
        distance = height * random.uniform(0.24, 0.28)
        end_y = start_y - distance
        start_x = center_x + random.uniform(-20, 20)
        end_x = start_x + random.uniform(-20, 20)
        duration = random.randint(400, 550)
        
    elif direction == "down":
        # Vuốt từ trên xuống để cuộn trang lên (vùng an toàn 35% - 65% màn hình)
        start_y = height * random.uniform(0.36, 0.42)
        distance = height * random.uniform(0.24, 0.28)
        end_y = start_y + distance
        start_x = center_x + random.uniform(-20, 20)
        end_x = start_x + random.uniform(-20, 20)
        duration = random.randint(400, 550)
        
    elif direction == "left":
        # Vuốt sang trái để chuyển ảnh tiếp theo trong gallery
        start_x = width * random.uniform(0.75, 0.85)
        end_x = width * random.uniform(0.18, 0.28)
        start_y = height * random.uniform(0.38, 0.50)
        end_y = start_y + random.uniform(-20, 20)
        duration = random.randint(300, 450)
        
    elif direction == "right":
        # Vuốt sang phải để quay lại ảnh trước
        start_x = width * random.uniform(0.18, 0.28)
        end_x = width * random.uniform(0.75, 0.85)
        start_y = height * random.uniform(0.38, 0.50)
        end_y = start_y + random.uniform(-20, 20)
        duration = random.randint(300, 450)
        
    else:
        raise ValueError(f"Hướng không hợp lệ: {direction}")
        
    return int(start_x), int(start_y), int(end_x), int(end_y), duration

def get_natural_tap_coords(x_range, y_range):
    """
    Sinh tọa độ chạm ngẫu nhiên trong một vùng hình chữ nhật để tránh bấm lặp lại cùng 1 pixel.
    """
    x = random.randint(int(x_range[0]), int(x_range[1]))
    y = random.randint(int(y_range[0]), int(y_range[1]))
    return x, y
