#import <XCTest/XCTest.h>

@interface KeyboardTests : XCTestCase
@property (nonatomic, strong) XCUIApplication *app;
@end

@implementation KeyboardTests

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
#ifdef KEYBOARD_TEST_APP_IDENTIFIER
    self.app = [[XCUIApplication alloc] initWithBundleIdentifier:KEYBOARD_TEST_APP_IDENTIFIER];
#else
    self.app = [[XCUIApplication alloc] init];
#endif
    self.app.launchArguments = @[@"-AppleLanguages", @"(en)", @"-AppleLocale", @"en_US"];
    [self.app launch];
    XCTAssertTrue([self waitForState:^BOOL(NSDictionary *s) {
        return [s[@"open"] boolValue] && [s[@"draft"] isEqual:@"Fern"] &&
               [s[@"save"][@"y"] doubleValue] > [s[@"input"][@"y"] doubleValue] + 0.015;
    } timeout:90], @"Expected the dialog with the synthetic profile name");
}

- (void)tapDialogControl:(NSString *)key {
    NSDictionary *position = [self dialogState][key];
    XCTAssertNotNil(position);
    CGFloat x = [position[@"x"] doubleValue];
    CGFloat y = [position[@"y"] doubleValue];
    XCTAssertTrue(x > 0 && x < 1 && y > 0 && y < 1);
    [[self.app coordinateWithNormalizedOffset:CGVectorMake(x, y)] tap];
}

- (void)replaceNameWith:(NSString *)name {
    [self tapDialogControl:@"input"];
    XCUIElement *keyboard = self.app.keyboards.firstMatch;
    XCTAssertTrue([keyboard waitForExistenceWithTimeout:12]);
    XCTAssertTrue([self waitForState:^BOOL(NSDictionary *s) {
        if (![s[@"keyboard"] boolValue]) return NO;
        double input = [s[@"input"][@"y"] doubleValue];
        double save = [s[@"save"][@"y"] doubleValue];
        double profile = [s[@"profile"][@"y"] doubleValue];
        double bottomControl = CGRectGetMinY(self.app.frame) + profile * CGRectGetHeight(self.app.frame);
        return save > input + 0.01 && profile > save + 0.01 && bottomControl < CGRectGetMinY(keyboard.frame);
    } timeout:12], @"Both choices must stay above the software keyboard");
    [self.app typeText:@"\b\b\b\b\b\b\b\b"];
    if (name.length > 0) [self.app typeText:name];
    XCTAssertTrue([self waitForState:^BOOL(NSDictionary *s) {
        return [s[@"draft"] isEqual:name];
    } timeout:5], @"The field should reflect native keyboard input");
}

- (void)expectOneCommit:(NSString *)action withName:(NSString *)name {
    XCTAssertTrue([self waitForState:^BOOL(NSDictionary *s) {
        return ![s[@"open"] boolValue] && [s[@"count"] integerValue] == 1 &&
               [s[@"action"] isEqual:action] && [s[@"value"] isEqual:name];
    } timeout:10]);
    [NSThread sleepForTimeInterval:0.4];
    XCTAssertEqual([[self dialogState][@"count"] integerValue], (NSInteger)1);
}

- (void)testSaveWithKeyboardVisible {
    [self replaceNameWith:@"Clover"];
    [self tapDialogControl:@"save"];
    [self expectOneCommit:@"custom" withName:@"Clover"];
}

- (void)testReturnSubmitsName {
    [self replaceNameWith:@"Moss"];
    [self.app typeText:@"\n"];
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
