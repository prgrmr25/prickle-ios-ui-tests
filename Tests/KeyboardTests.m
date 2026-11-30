#import <XCTest/XCTest.h>

@interface KeyboardTests : XCTestCase
@property (nonatomic, strong) XCUIApplication *app;
@property (nonatomic, strong) NSMutableDictionary *checks;
@property (nonatomic) NSUInteger serial;
@end

@implementation KeyboardTests

- (void)record:(NSString *)name passed:(BOOL)passed {
    self.checks[name] = @(passed);
    self.serial += 1;
    NSDictionary *snapshot = @{@"prickleNativeCheckpoints": @1, @"test": self.name,
                               @"serial": @(self.serial), @"checks": self.checks};
    NSData *data = [NSJSONSerialization dataWithJSONObject:snapshot options:0 error:nil];
    XCTAttachment *attachment = [XCTAttachment attachmentWithData:data uniformTypeIdentifier:@"public.json"];
    attachment.name = @"NativeKeyboardChecks";
    attachment.lifetime = XCTAttachmentLifetimeKeepAlways;
    [self addAttachment:attachment];
}

- (NSDictionary *)dialogState {
    XCUIElement *probe = self.app.staticTexts[@"SyntheticKeyboardProbe"];
    if (!probe.exists || ![probe.value isKindOfClass:NSString.class]) return @{};
    NSData *data = [(NSString *)probe.value dataUsingEncoding:NSUTF8StringEncoding];
    id state = [NSJSONSerialization JSONObjectWithData:data options:0 error:nil];
    return [state isKindOfClass:NSDictionary.class] ? state : @{};
}

- (BOOL)waitForState:(BOOL (^)(NSDictionary *))matches timeout:(NSTimeInterval)timeout {
    NSDate *deadline = [NSDate dateWithTimeIntervalSinceNow:timeout];
    do {
        if (matches([self dialogState])) return YES;
        [NSThread sleepForTimeInterval:0.15];
    } while ([deadline timeIntervalSinceNow] > 0);
    return NO;
}

- (void)setUp {
    [super setUp];
    self.continueAfterFailure = NO;
    self.checks = [NSMutableDictionary dictionary];
    self.serial = 0;
#ifdef KEYBOARD_TEST_APP_IDENTIFIER
    self.app = [[XCUIApplication alloc] initWithBundleIdentifier:KEYBOARD_TEST_APP_IDENTIFIER];
#else
    self.app = [[XCUIApplication alloc] init];
#endif
    self.app.launchArguments = @[@"-AppleLanguages", @"(en)", @"-AppleLocale", @"en_US"];
    [self.app launch];
    BOOL ready = [self waitForState:^BOOL(NSDictionary *s) {
        return [s[@"open"] boolValue] && [s[@"draft"] isEqual:@"Fern"] &&
               [s[@"save"][@"y"] doubleValue] > [s[@"input"][@"y"] doubleValue] + 0.015;
    } timeout:90];
    [self record:@"dialog_ready" passed:ready];
    XCTAssertTrue(ready, @"Expected the dialog with the synthetic profile name");
}

- (void)tapDialogControl:(NSString *)key {
    NSDictionary *position = [self dialogState][key];
    XCTAssertNotNil(position);
    CGFloat x = [position[@"x"] doubleValue];
    CGFloat y = [position[@"y"] doubleValue];
    XCTAssertTrue(x > 0 && x < 1 && y > 0 && y < 1);
    NSString *step = [key stringByAppendingString:@"_tap"];
    [self record:step passed:NO];
    [[self.app coordinateWithNormalizedOffset:CGVectorMake(x, y)] tap];
    [self record:step passed:YES];
}

- (XCUIElement *)keyboardKey:(NSArray<NSString *> *)names exactCase:(BOOL)exactCase {
    XCUIElement *keyboard = self.app.keyboards.firstMatch;
    NSArray<XCUIElementQuery *> *queries = @[keyboard.keys, keyboard.buttons, [keyboard descendantsMatchingType:XCUIElementTypeAny]];
    for (NSString *name in names) {
        NSPredicate *matches = [NSPredicate predicateWithFormat:exactCase
            ? @"identifier == %@ OR label == %@ OR value == %@"
            : @"identifier ==[c] %@ OR label ==[c] %@ OR value ==[c] %@", name, name, name];
        for (XCUIElementQuery *query in queries) {
            XCUIElement *key = [query matchingPredicate:matches].firstMatch;
            if (key.exists && key.hittable) return key;
        }
    }
    return nil;
}

- (void)tapLetter:(NSString *)letter {
    XCUIElement *key = [self keyboardKey:@[letter] exactCase:YES];
    if (!key) {
        XCUIElement *shift = [self keyboardKey:@[@"shift", @"shift key"] exactCase:NO];
        [self record:@"shift_key" passed:shift != nil];
        XCTAssertNotNil(shift, @"Expected the visible iOS Shift key");
        [shift tap];
        key = [self keyboardKey:@[letter] exactCase:YES];
    }
    [self record:@"letter_key" passed:key != nil];
    XCTAssertNotNil(key, @"Expected a visible iOS letter key in the requested case");
    [key tap];
}

- (void)replaceNameWith:(NSString *)name {
    [self tapDialogControl:@"input"];
    XCUIElement *keyboard = self.app.keyboards.firstMatch;
    BOOL keyboardShown = [keyboard waitForExistenceWithTimeout:12];
    [self record:@"system_keyboard" passed:keyboardShown];
    [self record:@"unity_keyboard" passed:[[self dialogState][@"keyboard"] boolValue]];
    XCTAssertTrue(keyboardShown, @"Expected the iOS software keyboard");
    BOOL geometry = [self waitForState:^BOOL(NSDictionary *s) {
        if (![s[@"keyboard"] boolValue]) return NO;
        double input = [s[@"input"][@"y"] doubleValue];
        double save = [s[@"save"][@"y"] doubleValue];
        double profile = [s[@"profile"][@"y"] doubleValue];
        double bottomControl = CGRectGetMinY(self.app.frame) + profile * CGRectGetHeight(self.app.frame);
        return save > input + 0.01 && profile > save + 0.01 && bottomControl < CGRectGetMinY(keyboard.frame);
    } timeout:12];
    [self record:@"geometry" passed:geometry];
    XCTAssertTrue(geometry, @"Both choices must stay above the software keyboard");
    [self record:@"delete_dispatch" passed:NO];
    XCUIElement *deleteKey = [self keyboardKey:@[@"delete", @"backspace", @"\b"] exactCase:NO];
    [self record:@"delete_key" passed:deleteKey != nil];
    XCTAssertNotNil(deleteKey, @"Expected a visible iOS Delete key");
    for (NSUInteger i = 0; i < 6; i++) {
        NSString *before = [self dialogState][@"draft"];
        if ([before isEqual:@""]) break;
        [deleteKey tap];
        BOOL changed = [self waitForState:^BOOL(NSDictionary *s) { return ![s[@"draft"] isEqual:before]; } timeout:1];
        if (!changed) break;
    }
    [self record:@"delete_dispatch" passed:YES];
    BOOL cleared = [self waitForState:^BOOL(NSDictionary *s) { return [s[@"draft"] isEqual:@""]; } timeout:5];
    [self record:@"prefill_cleared" passed:cleared];
    XCTAssertTrue(cleared, @"Expected the native editor to clear the prefill");
    if (name.length > 0) {
        [self record:@"type_dispatch" passed:NO];
        for (NSUInteger i = 0; i < name.length; i++) {
            [self tapLetter:[name substringWithRange:NSMakeRange(i,1)]];
            NSString *prefix = [name substringToIndex:i+1];
            BOOL updated = [self waitForState:^BOOL(NSDictionary *s) {return [s[@"draft"] isEqual:prefix];} timeout:3];
            [self record:@"letter_updates" passed:updated];
            XCTAssertTrue(updated, @"Expected the visible keyboard tap to update the draft");
        }
        [self record:@"type_dispatch" passed:YES];
    }
    BOOL retained = [self waitForState:^BOOL(NSDictionary *s) {
        return [s[@"draft"] isEqual:name];
    } timeout:5];
    [self record:@"draft_retained" passed:retained];
    XCTAssertTrue(retained, @"The field should reflect native keyboard input");
}

- (void)expectOneCommit:(NSString *)action withName:(NSString *)name {
    BOOL committed = [self waitForState:^BOOL(NSDictionary *s) {
        return ![s[@"open"] boolValue] && [s[@"count"] integerValue] == 1 &&
               [s[@"action"] isEqual:action] && [s[@"value"] isEqual:name];
    } timeout:10];
    NSDictionary *end = [self dialogState];
    [self record:@"closed" passed:end[@"open"] && ![end[@"open"] boolValue]];
    [self record:@"callback_count" passed:[end[@"count"] integerValue] == 1];
    [self record:@"callback_action" passed:[end[@"action"] isEqual:action]];
    [self record:@"callback_value" passed:[end[@"value"] isEqual:name]];
    XCTAssertTrue(committed, @"Expected one confirmation with the chosen name");
    [NSThread sleepForTimeInterval:0.4];
    BOOL exactlyOnce = [[self dialogState][@"count"] integerValue] == 1;
    [self record:@"exactly_once" passed:exactlyOnce];
    XCTAssertTrue(exactlyOnce);
}

- (void)testSaveWithKeyboardVisible {
    [self replaceNameWith:@"Clover"];
    [self tapDialogControl:@"save"];
    [self expectOneCommit:@"custom" withName:@"Clover"];
}

- (void)testReturnSubmitsName {
    [self replaceNameWith:@"Moss"];
    [self record:@"return_dispatch" passed:NO];
    XCUIElement *done = [self keyboardKey:@[@"Done", @"Return", @"\n"] exactCase:NO];
    [self record:@"done_key" passed:done != nil];
    XCTAssertNotNil(done, @"Expected a visible native Done or Return key");
    [done tap];
    [self record:@"return_dispatch" passed:YES];
    [self expectOneCommit:@"custom" withName:@"Moss"];
}

- (void)testEmptyNameUsesProfile {
    [self replaceNameWith:@""];
    [self tapDialogControl:@"save"];
    [self expectOneCommit:@"profile" withName:@"Fern"];
}

- (void)testChooseProfileName {
    [self tapDialogControl:@"profile"];
    [self expectOneCommit:@"profile" withName:@"Fern"];
}
@end
