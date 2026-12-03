// --- LECTOR DE PULSOS PRU0 ---
// Rising edges counter

// ------------- NOTES ------------------
// Time ON for each channel: 64clocks (320ns)
// Time OFF for each channel: 64clocks (320ns)

.origin 0
.entrypoint INIT

#include "PRUassLecture.hp"

#define PIN_MASK 0x0F
#define PIN_CH1 0x01
#define PIN_CH2 0x02
#define PIN_CH3 0x04
#define PIN_CH4 0x08

// r3  = iteraciones restantes (1 muestra por vuelta)
// r12 = muestra actual
// r2  = muestra anterior, inverted! 1 means the sample was low.
// r7 = actual result
// r8 = registro para traspasar valores
// r14 = destino en shared RAM
// r20-r23  = individual channels counters

INIT:
    LBCO    r0, CONST_PRUCFG, 4, 4
    CLR     r0, r0, 4
    SBCO    r0, CONST_PRUCFG, 4, 4
    MOV     r14, 0x10000

    LDI     r4, 0       // sets r4 to 0
    // Configure the programmable pointer register for PRU by setting c24_pointer // related to pru data RAM. Where the commands will be found
    // This will make C24 point to 0x00000000 (PRU data RAM).
    MOV r0, OWN_RAM | OWN_RAMoffset// | OWN_RAMoffset
    MOV r10, 0x24000+0x20// | C24add//CONST_PRUDRAM
    SBBO    r0, r10, 0, 4//SBCO r0, CONST_PRUDRAM, 0, 4  // Load the base address of PRU0 Data RAM into C

CMDLOOP:
    QBBC    CMDLOOP, r31, 30
    LDI     r0, 21                  // ARM_PRU0_INTERRUPT
    SBCO    r0, C0, 0x24, 4         // SICR: limpia el evento 21
CMDLOOP2:// Double verification of host sending start command
    LBCO    r0.b0, CONST_PRUDRAM, 0, 1 // Load to r0 the content of CONST_PRUDRAM with offset 0, and 1 bytes
    QBEQ    CMDLOOP, r0.b0, 0 // loop until we get an instruction
    SBCO    r4.b0, CONST_PRUDRAM, 0, 1

    MOV     r3, 2000000            // window time = r3 * 125 ns = 0,250 s. the block has 80 instructions
    LDI     r20, 0
    LDI     r21, 0
    LDI     r22, 0
    LDI     r23, 0

    AND     r12, r31, PIN_MASK      // La primera muestra en 1 no cuenta.
    NOT     r2,  r12        //  Si es 1, r2 sera 0 y no contará. valid for 12=0

COUNT_LOOP:     // 25 instructions each iteration
    AND     r12, r31, PIN_MASK      // reads the 4 pins
    AND     r7,  r12, r2            // rising edge: first=1 and then=0. only counts if r12 and r2 is 1.
    NOT     r2,  r12                // Saving the new sample to act in the next loop as the previous
    
    AND r8, r7, PIN_CH1         // sumamos solo lo que haya en el canal 1
    MIN r8, r8, 1               // sumar solo "1"
    ADD r20, r20, r8
    LDI    r8, 0

    AND r8, r7, PIN_CH2
    MIN r8, r8, 1
    ADD r21, r21, r8
    LDI    r8, 0

    AND r8, r7, PIN_CH3
    MIN r8, r8, 1
    ADD r22, r22, r8
    LDI    r8, 0
    
    AND r8, r7, PIN_CH4
    MIN r8, r8, 1
    ADD r23, r23, r8
    LDI    r8, 0

    NOP     // padding
    NOP
    NOP
    NOP

    SUB     r3,  r3, 1              // substraction window
    QBNE    COUNT_LOOP, r3, 0

    SBBO    r20, r14, 0, 16         // r20..r23 saved in register r14

    MOV     r31.b0, PRU0_ARM_INTERRUPT + 16
    JMP     CMDLOOP

EXIT:
    HALT
ERR:
    HALT