// VR crank scope - test firmware for the MEGA144 H7 (STM32H743) on a
// Speeduino v0.4 board. It REPLACES the ECU firmware while it is flashed:
// the board does nothing but sample three signals and stream them over USB.
//
//   crank input : PD3 (Arduino D19, the Speeduino crank pin), digital
//   VR+         : Speeduino TPS input (IDC pin 22, Mega A2, PA2), 12-bit, ADC1
//   VR-         : Speeduino O2 input  (IDC pin 21, Mega A8, PB0), 12-bit, ADC2
//
// TPS and O2 are used because they have no pull-up on the Speeduino board,
// so the external bias resistors can be low enough to keep the delay from
// the board's 0.1 uF + 470 R + 0.22 uF input filter small. The PC display
// corrects for what delay remains.
//
// The VR conditioner (MAX9926) reads the sensor differentially, so both
// sensor wires are sampled and the PC shows VR+ minus VR-. All three signals
// are taken at the same instant, 50,000 times a second, and sent as four
// bytes per sample (only the first has bit 7 set):
//     0x80 | (crank << 6) | (vrPlus >> 7)
//     vrPlus & 0x7F
//     vrMinus >> 7
//     vrMinus & 0x7F
//
// Command from the PC: 0xDF sent four times reboots into the STM32 USB
// bootloader (DFU) for re-flashing.
//
// Build: Arduino STM32 core, board "Generic H743ZITx", USB = CDC generic Serial.
// The clock runs from the chip's internal oscillator, so the sample rate is
// accurate to about 1 %.

#include <Arduino.h>

// ---- reboot-to-bootloader -------------------------------------------------
// A flag at the top of DTCM RAM (not used by the linker script) survives a
// reset. It is checked before any clock or peripheral is set up.
#define DFU_FLAG   (*(volatile uint32_t *)0x2001FFF0u)
#define DFU_MAGIC  0xB007D0F0u
#define SYSMEM     0x1FF09800u   // STM32H743 system bootloader

__attribute__((constructor(90))) static void dfuCheck() {
  if (DFU_FLAG == DFU_MAGIC) {
    DFU_FLAG = 0;
    __set_MSP(*(uint32_t *)SYSMEM);
    ((void (*)(void))(*(uint32_t *)(SYSMEM + 4)))();
    while (1) {}
  }
}

// ---- pins -----------------------------------------------------------------
#define VR_PLUS_PIN   PA2              // Mega A2 = Speeduino TPS input, IDC pin 22
#define VR_PLUS_CH    ADC_CHANNEL_14
#define VR_MINUS_PIN  PB0              // Mega A8 = Speeduino O2 input, IDC pin 21
#define VR_MINUS_CH   ADC_CHANNEL_9

// Speeduino v0.4 outputs, held OFF so nothing is driven while this runs:
// injectors D8-D12, coils D40 D38 D52 D50, VVT/idle/boost D4-D7,
// fuel pump D45, fan D47, tacho D49.
static const uint32_t HOLD_LOW[] = {PC6, PC7, PC8, PC9, PA8, PB3, PG15, PE6, PE4,
                                    PD8, PD9, PD10, PD11, PB8, PE1, PE3};
#define STEPPER_ENABLE PE15   // D24, DRV8825 enable is active low: hold HIGH

// ---- sample buffer --------------------------------------------------------
#define BUF_SIZE 65536u        // power of two, multiple of 4
static uint8_t buf[BUF_SIZE];
static volatile uint32_t head = 0, tail = 0;
static volatile uint8_t prevCrank = 0;

static ADC_HandleTypeDef hadc1, hadc2;
static HardwareTimer *timer;

// Runs 50,000 times a second. Reads the two conversions started on the
// previous tick, then starts the next pair and reads the crank pin.
static void tick() {
  uint32_t a = ADC1->DR & 0x0FFF;
  uint32_t b = ADC2->DR & 0x0FFF;
  uint8_t crank = prevCrank;
  LL_ADC_REG_StartConversion(ADC1);
  LL_ADC_REG_StartConversion(ADC2);
  prevCrank = (GPIOD->IDR >> 3) & 1;

  uint32_t h = head;
  if (((h - tail) & (BUF_SIZE - 1)) < BUF_SIZE - 4) {
    buf[h] = 0x80 | (crank << 6) | (uint8_t)(a >> 7);
    buf[h + 1] = (uint8_t)(a & 0x7F);
    buf[h + 2] = (uint8_t)(b >> 7);
    buf[h + 3] = (uint8_t)(b & 0x7F);
    head = (h + 4) & (BUF_SIZE - 1);
  }
}

static void adcSetup(ADC_HandleTypeDef *h, ADC_TypeDef *inst, uint32_t channel) {
  h->Instance = inst;
  h->Init.ClockPrescaler = ADC_CLOCK_ASYNC_DIV4;      // 80 MHz / 4
  h->Init.Resolution = ADC_RESOLUTION_12B;
  h->Init.ScanConvMode = ADC_SCAN_DISABLE;
  h->Init.EOCSelection = ADC_EOC_SINGLE_CONV;
  h->Init.LowPowerAutoWait = DISABLE;
  h->Init.ContinuousConvMode = DISABLE;
  h->Init.NbrOfConversion = 1;
  h->Init.DiscontinuousConvMode = DISABLE;
  h->Init.ExternalTrigConv = ADC_SOFTWARE_START;
  h->Init.ExternalTrigConvEdge = ADC_EXTERNALTRIGCONVEDGE_NONE;
  h->Init.ConversionDataManagement = ADC_CONVERSIONDATA_DR;
  h->Init.Overrun = ADC_OVR_DATA_OVERWRITTEN;
  h->Init.LeftBitShift = ADC_LEFTBITSHIFT_NONE;
  h->Init.OversamplingMode = DISABLE;
  HAL_ADC_Init(h);

  ADC_ChannelConfTypeDef ch = {};
  ch.Channel = channel;
  ch.Rank = ADC_REGULAR_RANK_1;
  ch.SamplingTime = ADC_SAMPLETIME_32CYCLES_5;
  ch.SingleDiff = ADC_SINGLE_ENDED;
  ch.OffsetNumber = ADC_OFFSET_NONE;
  ch.Offset = 0;
  HAL_ADC_ConfigChannel(h, &ch);
}

// The USB clock comes from the internal 48 MHz oscillator; lock it to the
// PC's USB frame timing so it stays inside the USB tolerance.
static void usbClockRecovery() {
  __HAL_RCC_CRS_CLK_ENABLE();
  RCC_CRSInitTypeDef crs = {};
  crs.Prescaler = RCC_CRS_SYNC_DIV1;
  crs.Source = RCC_CRS_SYNC_SOURCE_USB2;
  crs.Polarity = RCC_CRS_SYNC_POLARITY_RISING;
  crs.ReloadValue = __HAL_RCC_CRS_RELOADVALUE_CALCULATE(48000000, 1000);
  crs.ErrorLimitValue = RCC_CRS_ERRORLIMIT_DEFAULT;
  crs.HSI48CalibrationValue = RCC_CRS_HSI48CALIBRATION_DEFAULT;
  HAL_RCCEx_CRSConfig(&crs);
}

void setup() {
  for (uint32_t p : HOLD_LOW) {
    pinMode(p, OUTPUT);
    digitalWrite(p, LOW);
  }
  pinMode(STEPPER_ENABLE, OUTPUT);
  digitalWrite(STEPPER_ENABLE, HIGH);
  pinMode(PD3, INPUT);
  pinMode(VR_PLUS_PIN, INPUT_ANALOG);
  pinMode(VR_MINUS_PIN, INPUT_ANALOG);

  usbClockRecovery();
  Serial.begin(115200);

  // Both converters are configured before either is switched on: they share
  // one clock setting, which can only be written while both are off.
  adcSetup(&hadc1, ADC1, VR_PLUS_CH);
  adcSetup(&hadc2, ADC2, VR_MINUS_CH);
  HAL_ADCEx_Calibration_Start(&hadc1, ADC_CALIB_OFFSET, ADC_SINGLE_ENDED);
  HAL_ADCEx_Calibration_Start(&hadc2, ADC_CALIB_OFFSET, ADC_SINGLE_ENDED);
  HAL_ADC_Start(&hadc1);          // switches the converter on, runs a first conversion
  HAL_ADC_Start(&hadc2);

  timer = new HardwareTimer(TIM6);
  timer->setOverflow(50000, HERTZ_FORMAT);
  timer->attachInterrupt(tick);
  timer->resume();
}

void loop() {
  // send whatever has been sampled
  uint32_t h = head, t = tail;
  if (h != t) {
    uint32_t n = (h > t) ? (h - t) : (BUF_SIZE - t);
    if (n > 4096) n = 4096;
    Serial.write(&buf[t], n);     // returns at once if no program has the port open
    tail = (t + n) & (BUF_SIZE - 1);
  }

  static uint8_t dfuCount = 0;
  while (Serial.available()) {
    uint8_t c = Serial.read();
    if (c == 0xDF) {
      if (++dfuCount >= 4) {
        DFU_FLAG = DFU_MAGIC;
        delay(20);
        NVIC_SystemReset();
      }
    } else {
      dfuCount = 0;
    }
  }
}
