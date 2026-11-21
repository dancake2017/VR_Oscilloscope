// VR crank scope - fast ADC streamer for Uno / Nano / Mega (16 MHz AVR).
//
// Free-running 10-bit ADC on A0, every conversion sent straight out the
// USB serial port at 1,000,000 baud as two bytes:
//     hi = 0x80 | (D2 << 6) | (value >> 7)   (bit 7 set -> start of sample)
//     lo = value & 0x7F                      (bit 7 clear)
//
// D2 is a digital sync input (no pull-up): wire it, through a 10k series
// resistor, to the conditioned crank signal at the ECU's trigger pin. It is
// read when a conversion finishes, which is the instant the NEXT analog
// sample is taken, so the PC pairs it with the following sample.
//
// One-letter commands from the PC:
//     'b' 38.5 kS/s (default)   'c' 19.2 kS/s   'd' 9.6 kS/s
//     '0'..'5' select analog input A0..A5
//
// The Arduino Serial library is deliberately not used: the UART is driven
// directly so the ADC interrupt can push bytes with no buffering delay.

#include <avr/io.h>
#include <avr/interrupt.h>

ISR(ADC_vect) {
  uint8_t lo = ADCL;               // must read ADCL first
  uint8_t hi = ADCH;
  uint16_t v = ((uint16_t)hi << 8) | lo;
  uint8_t d2 = (PIND & _BV(PD2)) ? 0x40 : 0;   // sync input, sampled now
  UDR0 = 0x80 | d2 | (uint8_t)(v >> 7);
  while (!(UCSR0A & _BV(UDRE0))) {}
  UDR0 = (uint8_t)(v & 0x7F);
}

static void setPrescaler(uint8_t bits) {
  ADCSRA = (ADCSRA & 0xF8) | bits;
}

void setup() {
  // UART0: 1 Mbaud, 8N1 (exact at 16 MHz with U2X)
  UCSR0A = _BV(U2X0);
  UBRR0 = 1;
  UCSR0C = _BV(UCSZ01) | _BV(UCSZ00);
  UCSR0B = _BV(RXEN0) | _BV(TXEN0);

  // ADC: AVcc reference, channel 0, free running, interrupt per conversion
  ADMUX = _BV(REFS0);
  ADCSRB = 0;
  DIDR0 = 0x3F;                    // digital input buffers off on A0..A5
  ADCSRA = _BV(ADEN) | _BV(ADSC) | _BV(ADATE) | _BV(ADIE) | 5;  // /32

  DDRD &= ~_BV(PD2);               // D2 input, pull-up off (3.3 V logic source)
  PORTD &= ~_BV(PD2);

  TIMSK0 = 0;                     // stop the millis() tick, nothing uses it
  sei();
}

void loop() {
  if (UCSR0A & _BV(RXC0)) {
    uint8_t c = UDR0;
    if (c == 'b') setPrescaler(5);        // /32  -> 38462 S/s
    else if (c == 'c') setPrescaler(6);   // /64  -> 19231 S/s
    else if (c == 'd') setPrescaler(7);   // /128 ->  9615 S/s
    else if (c >= '0' && c <= '5') ADMUX = _BV(REFS0) | (c - '0');
  }
}
