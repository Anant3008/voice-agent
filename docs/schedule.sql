SELECT t.name AS technician, s.starts AT TIME ZONE 'Asia/Kolkata' AS local_start,
       c.name AS customer, v.appliance, v.status
FROM slots s
JOIN technicians t ON t.id = s.technician_id
LEFT JOIN bookings b ON b.slot_id = s.id
LEFT JOIN visits v ON v.id = b.visit_id
LEFT JOIN customers c ON c.id = v.customer_id
WHERE (s.starts AT TIME ZONE 'Asia/Kolkata')::date =
      (now() AT TIME ZONE 'Asia/Kolkata')::date + 1
ORDER BY t.name, s.starts;
