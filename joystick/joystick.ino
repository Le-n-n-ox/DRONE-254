// ESP32 Joystick: VRx->GPIO34, VRy->GPIO35, SW->GPIO32, VCC->3.3V, GND->GND
void setup(){ Serial.begin(115200); pinMode(32, INPUT_PULLUP); }
void loop(){
  Serial.print(analogRead(34) >> 2); Serial.print(',');   // 12-bit -> 0..1023
  Serial.print(analogRead(35) >> 2); Serial.print(',');
  Serial.println(digitalRead(32));
  delay(20);
}
